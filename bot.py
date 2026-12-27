"""청년 맞춤 지원정보 봇.

uv run bot.py --demo         토큰과 인터넷 없이 추천과 상세 카드 확인
uv run bot.py                시연용 데이터로 Discord 실행
uv run bot.py --dm-preview   명령 등록 없이 소유자의 1:1 대화만 로컬에서 실행
uv run bot.py --dm-preview --launcher-channel 채널ID --post-launcher   지정 채널에 대화 버튼을 한 번 게시
uv run bot.py --backend graph    팀 그래프를 연결하고 이미 게시한 1:1 버튼도 처리

DISCORD_BOT_TOKEN은 서버 환경변수 또는 로컬 .env에서만 읽는다.
DISCORD_GUILD_ID를 설정하면 해당 테스트 서버에만 명령을 등록한다.
"""

import argparse
import asyncio
import hashlib
import logging
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from collections.abc import Iterator
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Protocol, get_args
from uuid import uuid4

import discord
from discord import app_commands, ui
from discord.ext import tasks
from dotenv import load_dotenv
from followups import suggest_followups

from schema import (
    OUT_OF_SCOPE,
    Action,
    BotRequest,
    BotResponse,
    Employment,
    FollowupQuestion,
    Interest,
    Policy,
    UserProfile,
)

SESSION_TTL = 30 * 60
# 외부 검색·모델 응답이 늦어도 첫 체험을 30초에 중단하지 않도록 여유를 둔다.
REQUEST_TIMEOUT = 60
SESSION_EXPIRED = "세션이 만료되었거나 결과가 바뀌었어요. 다시 질문하거나 추천을 받아 주세요."
SessionKey = tuple[int | None, int]


class Backend(Protocol):
    """LangGraph와 시연용 백엔드가 공통으로 제공하는 비동기 호출 방식이다."""

    async def ainvoke(self, payload: dict) -> dict:
        """입력을 받아 BotResponse와 호환되는 결과를 반환한다."""
        ...


class DemoBackend:
    """실제 자격 심사나 검색을 수행하지 않는 가상 사업 세 가지다."""

    policies = (
        Policy(
            policy_id="demo-job", title="구직 준비비 지원", source="시연 자료",
            reason="만 19~34세 청년의 구직 활동을 지원하는 예시예요.",
            eligibility="만 19~34세 미취업 청년", additional_check="미취업 여부, 졸업 여부와 소득 기준",
            benefit="면접 교통비와 자격시험 응시료 지원",
            documents="구직 활동 확인서, 지출 영수증", application="온라인 신청서에 증빙 첨부",
            deadline="상시 접수 예시",
        ),
        Policy(
            policy_id="demo-home", title="청년 주거비 지원", source="시연 자료",
            reason="서울 거주 청년의 월세 부담을 줄이는 예시예요.",
            eligibility="서울에서 월세로 거주하는 만 19~39세 청년", additional_check="무주택 여부와 임대차 조건",
            benefit="월세 일부 지원", documents="임대차계약서, 월세 납부 내역",
            application="관할 주민센터에 신청", deadline="일정 확인 필요",
        ),
        Policy(
            policy_id="demo-welfare", title="생활 복지 지원", source="시연 자료",
            reason="생활비 지원이 필요한 청년을 위한 예시예요.",
            eligibility="소득 기준을 충족하는 만 19~39세 청년", additional_check="가구원 수와 소득 기준",
            benefit="생활용품 구매 바우처 제공", documents="가구 소득 확인 서류",
            application="복지 상담 후 신청서 제출", deadline="일정 확인 필요",
        ),
    )

    @staticmethod
    def matches(profile: UserProfile, policy: Policy) -> bool:
        """실제 정책 판정과 분리된 시연용 나이·지역·관심 분야 조건을 적용한다."""
        if not 19 <= profile.age <= 39:
            return False
        if profile.interest not in {"지원금", "전체"}:
            categories = {"취업": "demo-job", "주거": "demo-home", "복지": "demo-welfare"}
            if categories.get(profile.interest) != policy.policy_id:
                return False
        if policy.policy_id == "demo-job":
            return profile.age <= 34 and profile.employment not in {"재직", "자영업"}
        if policy.policy_id == "demo-home":
            return profile.region.split()[0] in {"서울", "서울시", "서울특별시"}
        return True

    async def ainvoke(self, payload: dict) -> dict:
        """시연 시나리오에 맞춰 추천, 상세 또는 안내를 돌려준다."""
        req = BotRequest.model_validate(payload)
        text = req.question.replace(" ", "")
        if req.action == "recommend":
            profile = req.user_profile
            if not profile:
                return {"status": "need_input", "answer": "맞춤 추천을 받으려면 조건을 먼저 알려 주세요."}
            choices = [p for p in self.policies if self.matches(profile, p)]
            if not choices:
                return {"status": "empty", "answer": "해당 조건의 시연 자료가 없어요. 실제 자격은 공식 공고에서 확인해 주세요."}
            return {
                "status": "success",
                "answer": f"조건에 맞는 예시 {len(choices)}건이에요. 아래에서 하나를 선택하면 서류와 신청 방법을 볼 수 있어요.",
                "policies": choices, "visited_nodes": ["조건 비교", "추천"],
            }

        if any(word in text for word in ("당첨", "선정됐", "선정결과", "선정여부", "확률", "합격")):
            return {"status": "out_of_scope", "answer": OUT_OF_SCOPE}

        keywords = {
            "demo-job": ("취업", "면접", "구직", "취준", "일자리", "응시료"),
            "demo-home": ("주거", "월세", "임차료"),
            "demo-welfare": ("복지", "생활비", "생활용품"),
        }
        topic = text.replace("미취업", "")
        policy = next((p for p in self.policies if any(k in topic for k in keywords[p.policy_id])), None)
        related = any(k in text for k in (
            "신청", "기간", "서류", "대상", "자격", "기한", "마감", "혜택", "언제", "어디", "어떻게",
            "준비물", "필요해", "조건", "누가", "증빙",
        ))
        if req.action == "detail" or (not policy and related):
            policy = next((p for p in self.policies if p.policy_id == req.policy_id), None)
        if not policy:
            if related:
                return {"status": "need_input", "answer": "어떤 정책인가요? ‘주거비 지원 서류’처럼 정책명도 적어 주세요."}
            return {"status": "out_of_scope", "answer": OUT_OF_SCOPE}
        return {
            "status": "success", "answer": "선택한 정책의 상세 예시예요.",
            "policies": [policy], "visited_nodes": ["상세 조회", "답변"],
        }


@dataclass
class Session:
    """사용자의 조건과 마지막으로 본 정책만 메모리에 둔다."""

    profile: UserProfile | None = None
    selected: Policy | None = None
    results: list[Policy] = field(default_factory=list)
    followups: list[FollowupQuestion] = field(default_factory=list)
    updated: float = field(default_factory=time.monotonic)
    request_no: int = 0
    revision: str = field(default_factory=lambda: uuid4().hex)


class Sessions:
    """서버와 사용자 조합별로 세션을 분리한다."""

    def __init__(self) -> None:
        """빈 세션 저장소를 만든다."""
        self.items: dict[SessionKey, Session] = {}

    def find(self, key: SessionKey) -> Session | None:
        """만료된 조건을 재사용하지 않는다."""
        session = self.items.get(key)
        if session and time.monotonic() - session.updated >= SESSION_TTL:
            self.reset(key)
            return None
        return session

    def touch(self, key: SessionKey) -> Session:
        """요청 시에만 최근 활동 시간을 갱신한다."""
        session = self.find(key) or Session()
        session.updated = time.monotonic()
        self.items[key] = session
        return session

    def reset(self, key: SessionKey) -> None:
        """조건과 선택 이력을 함께 삭제한다."""
        self.items.pop(key, None)

    def purge(self) -> None:
        """재접속하지 않은 사용자의 만료된 세션도 정리한다."""
        for key in list(self.items):
            self.find(key)


async def get_answer(backend: Backend, request: BotRequest) -> BotResponse:
    """개인 식별자 없이 그래프를 호출하고 잘못된 응답과 지연을 처리한다."""
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            raw = await backend.ainvoke(request.model_dump(mode="json"))
            response = BotResponse.model_validate(raw)
            response.followups = suggest_followups(response, request.question)
            return response
    except TimeoutError:
        return BotResponse(status="error", answer="조회가 지연되고 있어요. 잠시 후 다시 시도해 주세요.")
    except (ValueError, TypeError, OSError, RuntimeError, LookupError):
        # 응답 원문과 예외에는 사용자 입력이 포함될 수 있다.
        return BotResponse(status="error", answer="정책 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")


async def update_answer(
    event: discord.Interaction, reply: discord.WebhookMessage | None = None, **fields: Any,
) -> None:
    """모달의 후속 비공개 메시지와 일반 상호작용의 응답을 각각 갱신한다."""
    if reply is not None:
        await reply.edit(**fields)
    else:
        await event.edit_original_response(**fields)


def session_key(interaction: discord.Interaction, *, private_chat: bool = False) -> SessionKey:
    """채널에서 시작한 1:1 대화는 본인의 DM과 같은 조건을 사용한다."""
    return (None if private_chat else interaction.guild_id), interaction.user.id


def clip(text: str, limit: int) -> str:
    """Discord 카드의 글자 수 제한을 지키면서 말줄임을 표시한다."""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def append_followups(card: discord.Embed, followups: list[FollowupQuestion]) -> None:
    """번호 버튼과 대응하는 후속 질문 목록을 응답 카드에 붙인다."""
    if followups:
        card.add_field(
            name="이어서 궁금한 질문을 선택해 주세요",
            value="\n".join(f"**{number}번.** {choice.question}" for number, choice in enumerate(followups, 1)),
            inline=False,
        )


def render(response: BotResponse, *, demo: bool, detail: bool) -> discord.Embed:
    """추천·상세·안내를 같은 비공개 카드 형식으로 구성한다."""
    headings = {
        "success": "지원 정책 상세" if detail else "나에게 맞는 지원 정책",
        "need_input": "추가 정보가 필요해요", "empty": "조건에 맞는 결과가 없어요",
        "out_of_scope": OUT_OF_SCOPE, "error": "다시 시도해 주세요",
    }
    title = ("[시연용] " if demo else "") + headings[response.status]
    card = discord.Embed(
        title=title, description=clip(response.answer, 1200),
        colour=0x08776D if response.status == "success" else 0xB56522,
    )
    if response.status == "success":
        for index, policy in enumerate(response.policies, 1):
            fields = [("지원 내용", policy.benefit), ("추천 이유", policy.reason)]
            if detail:
                fields.extend([
                    ("지원 대상", policy.eligibility), ("구비서류", policy.documents),
                    ("신청 방법", policy.application),
                ])
            fields.extend([("추가 확인", policy.additional_check), ("신청 기간", policy.deadline or "확인 필요")])
            lines = [f"**{label}**  {clip(value, 130)}" for label, value in fields if value]
            source = f"{policy.source} · {policy.policy_id}" if policy.source else policy.policy_id
            url = str(policy.source_url or "")
            if url.startswith("https://") and len(url) <= 350:
                source = f"[{source}](<{url}>)"
            if policy.collected_at:
                source += f" · 수집 {policy.collected_at[:10]}"
            body = clip("\n".join(lines), 1000 - len(source)) + "\n" + source
            card.add_field(name=f"{index}. {policy.title}", value=body, inline=False)
    append_followups(card, response.followups)
    trace = []
    if demo:
        trace.append("가상 데이터 · 실제 모집 공고가 아닙니다")
    if response.visited_nodes:
        trace.append("경로  " + " → ".join(response.visited_nodes))
    if response.used_tools:
        trace.append("도구  " + ", ".join(response.used_tools))
    if trace:
        card.set_footer(text=clip("\n".join(trace), 450))
    return card


def render_recommendation(response: BotResponse, *, demo: bool) -> list[discord.Embed]:
    """맞춤 추천을 안내·정책 목록·후속 질문의 세 카드로 나눈다."""
    original = render(response, demo=demo, detail=False)
    summary = discord.Embed(
        title=("[시연용] " if demo else "") + "1. 나에게 맞는 지원정책",
        description=original.description, colour=0x08776D,
    )
    policies = discord.Embed(
        title=f"2. 추천 정책 {len(response.policies)}가지", colour=0x5865F2,
    )
    for item in original.fields[:len(response.policies)]:
        policies.add_field(name=clip(item.name, 256), value=item.value, inline=False)
    questions = discord.Embed(
        title="3. 이어서 궁금한 질문을 선택해 주세요",
        description="\n".join(
            f"**{number}번.** {choice.question}" for number, choice in enumerate(response.followups, 1)
        ) or "정책을 선택하면 확인 가능한 상세 내용을 보여 드려요.",
        colour=0xD49A36,
    )
    if original.footer.text:
        questions.set_footer(text=original.footer.text)
    # 여러 카드도 한 메시지의 6,000자 제한을 공유하므로 정책 출처와 질문을 남기고 안내를 줄인다.
    available = max(0, 6000 - len(policies) - len(questions) - len(summary.title or ""))
    summary.description = clip(summary.description or "", available) if available else None
    return [summary, policies, questions]


class ModalSelect(ui.Select):
    """모달에서 허용되지 않는 메시지용 옵션을 제외한다."""

    def to_component_dict(self) -> dict:
        """모달의 선택 메뉴에는 disabled 필드를 보내지 않는다."""
        data = super().to_component_dict()
        data.pop("disabled", None)
        return data


class ProfileModal(ui.Modal, title="맞춤 지원 정보 입력"):
    """개인 조건을 공개 채팅에 남기지 않고 입력받는다."""

    def __init__(self, bot: "YouthBot", revision: str, *, private_chat: bool = False) -> None:
        """연령·지역 입력란과 두 가지 선택 메뉴를 만든다."""
        super().__init__(timeout=300)
        self.bot = bot
        self.revision = revision
        self.private_chat = private_chat
        self.age = ui.TextInput(placeholder="예) 26", max_length=3)
        self.region = ui.TextInput(placeholder="예) 서울 마포구", max_length=32)
        self.employment = ModalSelect(
            options=[discord.SelectOption(label=v) for v in get_args(Employment)]
        )
        self.interest = ModalSelect(
            options=[discord.SelectOption(label=v) for v in get_args(Interest)]
        )
        self.add_item(ui.Label(text="만 나이", component=self.age))
        self.add_item(ui.Label(text="거주 지역 · 상세 주소 제외", component=self.region))
        self.add_item(ui.Label(text="취업 상태", component=self.employment))
        self.add_item(ui.Label(text="관심 분야", component=self.interest))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        """입력을 검증한 뒤 추천을 바로 요청한다."""
        key = session_key(interaction, private_chat=self.private_chat)
        session = self.bot.sessions.find(key)
        if not session or session.revision != self.revision:
            await interaction.response.send_message(SESSION_EXPIRED, ephemeral=True)
            return
        try:
            if not self.age.value.strip().isdecimal():
                raise ValueError
            profile = UserProfile(
                age=int(self.age.value), region=self.region.value,
                employment=self.employment.values[0], interest=self.interest.values[0],
            )
        except (ValueError, IndexError):
            await interaction.response.send_message(
                "만 나이는 숫자로, 지역은 ‘서울 마포구’처럼 입력해 주세요. 조건 입력 창을 다시 열어 주세요.",
                ephemeral=True,
            )
            return
        session.profile = profile
        session.selected = None
        session.results.clear()
        await self.bot.ask(interaction, "recommend", "내 조건에 맞는 정책을 추천해 주세요.",
                           private_chat=self.private_chat)


class PolicySelect(ui.Select):
    """서버 비공개 응답과 DM에 각각 독립적인 정책 선택 메뉴를 만든다."""

    def __init__(self, bot: "YouthBot", session: Session, *, private_chat: bool = False) -> None:
        """이 추천을 만든 세션에서만 사용할 수 있는 메뉴를 만든다."""
        self.bot = bot
        self.revision = session.revision
        self.private_chat = private_chat
        super().__init__(
            row=0,
            placeholder="정책을 선택하면 상세 내용을 보여 드려요",
            options=[discord.SelectOption(label=clip(p.title, 100), value=str(i))
                     for i, p in enumerate(session.results)],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        """이전 결과나 다른 사용자의 선택을 거절하고 해당 정책을 조회한다."""
        session = self.bot.sessions.find(session_key(interaction, private_chat=self.private_chat))
        if not session or session.revision != self.revision:
            await interaction.response.send_message(SESSION_EXPIRED, ephemeral=True)
            return
        if not self.values or self.values[0] not in {str(i) for i in range(len(session.results))}:
            await interaction.response.send_message(SESSION_EXPIRED, ephemeral=True)
            return
        policy = session.results[int(self.values[0])]
        await self.bot.ask(interaction, "detail", "지원 조건과 신청 방법을 알려 주세요.", policy,
                           private_chat=self.private_chat)


class FollowupButton(ui.Button):
    """현재 사용자의 최신 답변에 연결된 후속 질문을 실행한다."""

    def __init__(
        self, bot: "YouthBot", session: Session, choice: FollowupQuestion, number: int,
        *, private_chat: bool = False,
    ) -> None:
        """선택 번호와 정책 식별자 및 세션 유효 범위를 보관한다."""
        super().__init__(label=f"{number}번", style=discord.ButtonStyle.secondary, row=2)
        self.bot = bot
        self.session = session
        self.request_no = session.request_no
        self.choice = choice
        self.private_chat = private_chat

    async def callback(self, interaction: discord.Interaction) -> None:
        """다른 사람과 이전 답변의 버튼 사용을 차단하고 질문을 이어간다."""
        session = self.bot.sessions.find(session_key(interaction, private_chat=self.private_chat))
        if session is not self.session or session.request_no != self.request_no:
            await interaction.response.send_message(SESSION_EXPIRED, ephemeral=True)
            return
        policy = next((p for p in [*session.results, session.selected]
                       if p and p.policy_id == self.choice.policy_id), None)
        if policy is None:
            await interaction.response.send_message(SESSION_EXPIRED, ephemeral=True)
            return
        await self.bot.ask(interaction, "question", self.choice.question, policy, private_chat=self.private_chat)


class FollowupView(ui.View):
    """답변 아래에 번호로 고르는 후속 질문 버튼을 제공한다."""

    def __init__(
        self, bot: "YouthBot", session: Session, followups: list[FollowupQuestion], *, private_chat: bool = False,
    ) -> None:
        """정책에 근거가 있는 선택지만 버튼으로 추가한다."""
        super().__init__(timeout=900)
        self.followups = followups
        for number, choice in enumerate(followups, 1):
            self.add_item(FollowupButton(bot, session, choice, number, private_chat=private_chat))


class ResultView(FollowupView):
    """추천 결과에 정책 선택 메뉴를 붙인다."""

    def __init__(self, bot: "YouthBot", session: Session, followups: list[FollowupQuestion] | None = None) -> None:
        """이 추천의 선택 메뉴를 만든다."""
        super().__init__(bot, session, followups or [])
        self.menu = PolicySelect(bot, session)
        self.add_item(self.menu)


def welcome_card(demo: bool) -> discord.Embed:
    """다이렉트 메시지에서 바로 질문하거나 분야를 고르는 방법을 보여 준다."""
    card = discord.Embed(
        title="어떤 청년 지원을 찾고 계세요?",
        description=(
            "아래에 **“월세 지원 신청하려면 뭐가 필요해?”** 처럼 편하게 물어보세요.\n"
            "관심 분야를 누르거나 **맞춤 추천**에서 내 조건을 입력해도 돼요."
        ),
        colour=0x5865F2,
    )
    note = "시연용 가상 정책  ·  " if demo else ""
    card.set_footer(text=note + "입력 조건은 30분간 사용하지 않으면 지워져요. DM에는 개인정보를 적지 마세요.")
    return card


def demo_detail(policy: Policy, question: str) -> discord.Embed:
    """시연용 대화에서는 질문에 해당하는 항목을 먼저 보여 준다."""
    sections = [
        (("서류", "증빙", "준비물", "필요해", "필요한", "준비해야"), "필요한 서류", policy.documents),
        (("언제", "기한", "마감", "기간"), "신청 기간", policy.deadline),
        (("어떻게", "어디", "방법", "절차"), "신청 방법", policy.application),
        (("자격", "대상", "조건", "누가", "가능"), "지원 대상", policy.eligibility),
    ]
    lines = [f"**{label}**  {value}" for words, label, value in sections if any(w in question for w in words)]
    if not lines:
        lines = [f"**지원 내용**  {policy.benefit}", f"**지원 대상**  {policy.eligibility}",
                 f"**신청 방법**  {policy.application}"]
    card = discord.Embed(title=policy.title, description="\n".join(lines), colour=0x08776D)
    card.add_field(name="추가로 확인할 조건", value=policy.additional_check, inline=False)
    card.set_footer(text=f"시연용 가상 정책  ·  {policy.policy_id}  ·  상세 조회 → 답변")
    return card


class DirectMenu(ui.View):
    """대화가 다시 연결된 뒤에도 기존 안내의 버튼을 사용할 수 있게 한다."""

    def __init__(self, bot: "YouthBot") -> None:
        """분야별 질문과 조건 입력을 명령어 없이 실행하는 버튼을 만든다."""
        super().__init__(timeout=None)
        self.bot = bot
        for name, label, emoji in (("job", "취업", "💼"), ("home", "주거", "🏠"), ("living", "생활비", "🌱")):
            button = ui.Button(label=label, emoji=emoji, custom_id=f"youth:dm:{name}", row=0)
            button.callback = partial(self.topic, label=label)
            self.add_item(button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """서버나 미리보기 대상자가 아닌 계정의 요청을 차단한다."""
        return interaction.guild_id is None and self.bot.allows_dm(interaction.user.id)

    async def topic(self, interaction: discord.Interaction, *, label: str) -> None:
        """관심 분야를 고르면 같은 대화에서 바로 지원 내용을 안내한다."""
        await self.bot.ask(interaction, "question", f"{label} 지원을 알려 주세요.")

    @ui.button(label="맞춤 추천", emoji="✨", style=discord.ButtonStyle.primary, custom_id="youth:dm:profile", row=1)
    async def customize(self, interaction: discord.Interaction, button: ui.Button) -> None:
        """저장된 조건을 수정하거나 새 조건을 입력하는 창을 연다."""
        await self.bot.profile(interaction)

    @ui.button(label="조건 초기화", custom_id="youth:dm:reset", row=1)
    async def clear(self, interaction: discord.Interaction, button: ui.Button) -> None:
        """이 대화의 조건과 정책 선택만 초기화한다."""
        await self.bot.reset(interaction)


def launcher_card(demo: bool) -> discord.Embed:
    """채널에는 대화 시작 방법과 시연 여부만 공개한다."""
    card = discord.Embed(
        title="청년 맞춤 지원 챗봇",
        description=(
            "**나에게 맞는 지원을 찾아보세요.**\n"
            "만 나이, 거주 지역, 취업 상태, 관심 분야를 입력하면 "
            "최대 3개의 지원 정책을 추천해 드려요.\n\n"
            "추천은 나에게만 보이고 DM에서도 확인할 수 있어요.\n"
            "입력한 조건은 30분 동안 이용하지 않으면 지워져요."
        ),
        colour=0x5865F2,
    )
    if demo:
        card.set_footer(text="미리보기  ·  가상 정책으로 체험할 수 있어요.")
    return card


class PrivateQuestion(ui.Modal, title="청년 지원 챗봇과 1:1 대화"):
    """서버 버튼을 누른 자리에서 첫 질문을 바로 입력받는다."""

    def __init__(self, bot: "YouthBot") -> None:
        """비공개 질문 한 개를 입력받는다."""
        super().__init__(timeout=300)
        self.bot = bot
        self.question = ui.TextInput(
            placeholder="예) 월세 지원 신청에 필요한 서류는?", style=discord.TextStyle.paragraph, max_length=500,
        )
        self.add_item(ui.Label(
            text="어떤 지원이 궁금하세요?",
            description="답변은 나에게만 보이고 개인 DM으로도 와요. 개인정보는 적지 마세요.",
            component=self.question,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        """서버에서 질문한 본인에게만 응답한다."""
        text = self.question.value.strip()
        if not text:
            await interaction.response.send_message("질문을 입력해 주세요.", ephemeral=True, view=PrivateMenu(self.bot))
            return
        await self.bot.ask(interaction, "question", text, private_chat=True)


class PrivateMenu(ui.View):
    """화면을 전환하지 않고 같은 대화에 질문을 이어간다."""

    def __init__(
        self, bot: "YouthBot", results: Session | None = None, *,
        session: Session | None = None, followups: list[FollowupQuestion] | None = None,
    ) -> None:
        """추천 목록과 후속 질문, 조건 수정 및 초기화를 제공한다."""
        super().__init__(timeout=900)
        self.bot = bot
        if results:
            self.add_item(PolicySelect(bot, results, private_chat=True))
        if session:
            for number, choice in enumerate(followups or [], 1):
                self.add_item(FollowupButton(bot, session, choice, number, private_chat=True))

    @ui.button(label="이어서 질문하기", emoji="💬", style=discord.ButtonStyle.primary, row=1)
    async def question(self, interaction: discord.Interaction, button: ui.Button) -> None:
        """질문을 입력할 전용 창을 연다."""
        await interaction.response.send_modal(PrivateQuestion(self.bot))

    @ui.button(label="정보 수정", row=1)
    async def edit_profile(self, interaction: discord.Interaction, button: ui.Button) -> None:
        """1:1 대화에서 새 조건으로 다시 추천받는다."""
        await self.bot.private_profile(interaction)

    @ui.button(label="초기화", row=1)
    async def clear(self, interaction: discord.Interaction, button: ui.Button) -> None:
        """DM과 공유하는 추천 조건과 선택 내역을 지운다."""
        self.bot.sessions.reset((None, interaction.user.id))
        await interaction.response.send_message("맞춤 조건과 정책 선택을 지웠어요. DM 기록은 남아 있어요.", ephemeral=True)


class ChannelLauncher(ui.View):
    """서버 구성원이 자신의 DM으로만 대화를 시작할 수 있는 고정 버튼이다."""

    def __init__(self, bot: "YouthBot") -> None:
        """다시 실행한 뒤에도 기존 채널 버튼을 사용할 수 있게 한다."""
        super().__init__(timeout=None)
        self.bot = bot

    @ui.button(label="1:1 대화 시작", emoji="🤖", style=discord.ButtonStyle.primary, custom_id="youth:open-dm:v1")
    async def start(self, interaction: discord.Interaction, button: ui.Button) -> None:
        """대화 시작 시에는 언제나 조건 입력부터 진행한다."""
        if (not interaction.guild_id or interaction.user.bot
                or (self.bot.guild_id is not None and interaction.guild_id != self.bot.guild_id)
                or (self.bot.launcher_channel is not None and interaction.channel_id != self.bot.launcher_channel)
                or (self.bot.dm_preview and self.bot.launcher_channel is None)):
            await interaction.response.send_message("지정된 서버 채널에서 이용해 주세요.", ephemeral=True)
            return
        await self.bot.private_profile(interaction)


class ActivityLauncher(ui.View):
    """Activity 서버와 함께 제공하는 공개용 비공개 대화 시작 버튼이다."""

    def __init__(self, bot: "YouthBot") -> None:
        """재시작 뒤에도 Activity 시작 버튼을 처리한다."""
        super().__init__(timeout=None)
        self.bot = bot
        self.start = ui.Button(
            label="청년 지원 챗봇 열기", emoji="🤖", style=discord.ButtonStyle.primary,
            custom_id="youth:open-activity:v1",
        )
        self.start.callback = self.launch
        self.add_item(self.start)

    async def launch(self, interaction: discord.Interaction) -> None:
        """Activity의 지역별 허용 여부에 의존하지 않고 본인용 조건 입력을 연다."""
        if (not interaction.guild_id or interaction.user.bot
                or (self.bot.guild_id is not None and interaction.guild_id != self.bot.guild_id)
                or (self.bot.launcher_channel is not None and interaction.channel_id != self.bot.launcher_channel)):
            await interaction.response.send_message("지정된 서버 채널에서 이용해 주세요.", ephemeral=True)
            return
        # Activity 실행이 20060으로 거절되면 클릭 요청까지 폐기되어 입력창으로 재응답할 수 없다.
        await self.bot.private_profile(interaction)


class YouthBot(discord.Client):
    """서버에서는 명령만 처리하고 1:1 채팅에서는 일반 질문도 받는다."""

    def __init__(
        self, backend: Backend, guild_id: int | None = None, *, dm_preview: bool = False, welcome: bool = False,
        launcher_channel: int | None = None, post_launcher: bool = False, activity_enabled: bool = False,
    ) -> None:
        """미리보기에서는 실행 중인 서버 봇과 명령 처리가 겹치지 않게 한다."""
        intents = discord.Intents.none()
        intents.dm_messages = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none(), max_messages=None)
        self.backend = backend
        self.guild_id = guild_id
        self.sessions = Sessions()
        self.dm_preview = dm_preview
        self.welcome = welcome
        self.preview_owner: int | None = None
        self.launcher_channel = launcher_channel
        self.post_launcher = post_launcher
        self.activity_enabled = activity_enabled
        self.opened_dms: set[int] = set()
        if dm_preview:
            return
        self.tree = app_commands.CommandTree(self)
        self.tree.command(name="시작", description="사용 방법과 정보 보관 시간을 확인해요")(self.help_command)
        self.tree.command(name="정보입력", description="나의 조건을 입력하거나 수정하고 추천받아요")(self.profile)
        self.tree.command(name="추천", description="나에게 맞는 지원 정책을 최대 3건 찾아요")(self.recommend)
        self.tree.command(name="질문", description="정책의 자격·신청 방법·기한을 질문해요")(self.question)
        self.tree.command(name="초기화", description="내 입력 정보와 최근 선택을 삭제해요")(self.reset)

    @property
    def demo(self) -> bool:
        """현재 연결된 백엔드에 따라 시연 표시를 결정한다."""
        return isinstance(self.backend, DemoBackend)

    async def setup_hook(self) -> None:
        """미리보기는 개인 소유 앱에서만 허용하며 서버 명령을 변경하지 않는다."""
        self.add_view(DirectMenu(self))
        if self.dm_preview:
            app = self.application
            if not app or app.team or not app.owner:
                raise RuntimeError("개인 소유 앱에서만 1:1 미리보기를 사용할 수 있어요.")
            self.preview_owner = app.owner.id
            if self.welcome:
                room = await app.owner.create_dm()
                await room.send(embed=welcome_card(self.demo), view=DirectMenu(self), silent=True)
                print(f"Discord DM https://discord.com/channels/@me/{room.id}", flush=True)
        else:
            guild = discord.Object(id=self.guild_id) if self.guild_id else None
            if guild:
                self.tree.copy_global_to(guild=guild)
            if not self.activity_enabled:
                await self.tree.sync(guild=guild)
        # Discord는 이전 메시지의 버튼을 보존하지만 처리기는 프로세스마다 다시 등록해야 한다.
        if not self.dm_preview or self.launcher_channel is not None:
            self.add_view(ChannelLauncher(self))
            if self.activity_enabled:
                self.add_view(ActivityLauncher(self))
        if self.post_launcher:
            await self.publish_launcher()
        self.cleanup.start()

    async def publish_launcher(self) -> None:
        """명시한 서버와 채널에서만 게시하고 최근에 만든 버튼은 재사용한다."""
        channel = await self.fetch_channel(self.launcher_channel)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != self.guild_id:
            raise RuntimeError("지정한 서버의 텍스트 채널을 확인해 주세요.")
        view = ActivityLauncher(self) if self.activity_enabled else ChannelLauncher(self)
        card = launcher_card(self.demo)
        if self.activity_enabled:
            card.description = (
                "**나에게 맞는 지원을 찾아보세요.**\n"
                "아래 버튼을 누르면 본인만 볼 수 있는 조건 입력창이 열려요.\n"
                "조건 입력 후 비공개 응답과 개인 DM에서 대화할 수 있어요.\n\n"
                "나이·거주 지역·취업 상태·관심 분야를 입력하고, "
                "정책 추천과 신청 방법을 확인하세요. 입력한 조건과 답변은 본인의 화면에 표시돼요."
            )
        async for message in channel.history(limit=50):
            if message.author.id == self.user.id and any(
                getattr(item, "custom_id", None) == view.start.custom_id
                for row in message.components for item in getattr(row, "children", [])
            ):
                await message.edit(embed=card, view=view)
                print(f"기존 대화 버튼 갱신 {message.jump_url}", flush=True)
                return
        message = await channel.send(embed=card, view=view, silent=True)
        print(f"대화 버튼 {message.jump_url}", flush=True)

    def allows_dm(self, user_id: int) -> bool:
        """미리보기에서는 소유자와 직접 채널 버튼을 누른 사용자만 대화한다."""
        return not self.dm_preview or user_id == self.preview_owner or user_id in self.opened_dms

    async def on_message(self, message: discord.Message) -> None:
        """명령어 없이 보낸 1:1 질문, 맞춤 추천, 초기화를 처리한다."""
        if (message.guild is not None or not isinstance(message.channel, discord.DMChannel)
                or message.author.bot or not self.allows_dm(message.author.id)):
            return
        text = message.content.strip()
        if not text or len(text) > 500:
            await message.channel.send("궁금한 내용을 글로 500자 이내로 보내 주세요.")
            return
        key = (None, message.author.id)
        intent = "".join(text.split()).strip(".!?~")
        number = re.fullmatch(r"([123])번?", intent)
        if number:
            session = self.sessions.find(key)
            index = int(number[1]) - 1
            if not session or index >= len(session.followups):
                await message.channel.send("최근 답변에 표시된 1번·2번·3번 질문을 선택해 주세요.")
                return
            choice = session.followups[index]
            policy = next((p for p in [*session.results, session.selected]
                           if p and p.policy_id == choice.policy_id), None)
            if policy is None:
                await message.channel.send(SESSION_EXPIRED)
                return
            await self.ask(message, "question", choice.question, policy)
        elif intent in {"초기화", "초기화해줘", "조건초기화", "내정보삭제"}:
            self.sessions.reset(key)
            await message.channel.send("조건과 정책 선택을 지웠어요. Discord의 대화 기록은 그대로 남아요.")
        elif intent in {"안녕", "안녕하세요", "시작", "처음으로", "도움말", "메뉴", "지원금", "청년지원금"}:
            await message.channel.send(embed=welcome_card(self.demo), view=DirectMenu(self))
        elif intent in {"추천", "맞춤추천", "정책추천", "맞춤지원", "내조건", "조건변경", "정보입력"} or (
            self.demo and "추천" in intent
        ):
            session = self.sessions.find(key)
            if "추천" in intent and session and session.profile:
                await self.ask(message, "recommend", text)
            else:
                await message.channel.send("**맞춤 추천**을 눌러 나이, 지역, 취업 상태와 관심 분야를 알려 주세요.",
                                           view=DirectMenu(self))
        else:
            await self.ask(message, "question", text)

    @tasks.loop(minutes=1)
    async def cleanup(self) -> None:
        """만료된 사용자 데이터를 주기적으로 제거한다."""
        self.sessions.purge()

    async def close(self) -> None:
        """봇을 종료할 때 세션과 정리 작업을 해제한다."""
        self.cleanup.cancel()
        self.sessions.items.clear()
        self.opened_dms.clear()
        await super().close()

    async def help_command(self, interaction: discord.Interaction) -> None:
        """개인 조건 없이도 질문하는 방법과 저장 범위를 안내한다."""
        prefix = (
            "**시연 모드 · 가상 정책만 표시합니다.**\n"
            "예시로 만 26세, 서울 마포구, 미취업, 전체를 입력해 보세요.\n\n"
            if self.demo else ""
        )
        await interaction.response.send_message(
            prefix + "**청년 맞춤 지원정보**\n"
            "/정보입력 · 나이, 지역, 취업 상태, 관심 분야를 입력해 추천받아요.\n"
            "/추천 · 최대 3건 중 하나를 선택하면 상세 정보가 열려요.\n"
            "/질문 · ‘주거비 지원 서류는?’처럼 바로 질문하거나 선택한 정책에 대해 물어보세요.\n"
            "/초기화 · 이 서버에서 저장한 조건과 선택을 지워요.\n"
            "답변은 나에게만 보이며, 30분간 사용하지 않으면 세션이 만료돼요. "
            "정확한 주소나 주민등록번호는 입력하지 마세요.",
            ephemeral=True,
        )

    async def profile(self, interaction: discord.Interaction) -> None:
        """조건 입력 창을 연다."""
        session = self.sessions.touch(session_key(interaction))
        await interaction.response.send_modal(ProfileModal(self, session.revision))

    async def private_profile(self, interaction: discord.Interaction) -> None:
        """서버의 시작 버튼에서 개인 DM용 조건 입력 창을 바로 연다."""
        session = self.sessions.touch(session_key(interaction, private_chat=True))
        await interaction.response.send_modal(ProfileModal(self, session.revision, private_chat=True))

    async def recommend(self, interaction: discord.Interaction) -> None:
        """저장된 조건이 없으면 먼저 입력 창을 연다."""
        session = self.sessions.find(session_key(interaction))
        if not session or not session.profile:
            await self.profile(interaction)
            return
        await self.ask(interaction, "recommend", "내 조건에 맞는 정책을 추천해 주세요.")

    @app_commands.rename(text="내용")
    @app_commands.describe(text="정책명과 궁금한 점을 적어 주세요. 개인 식별 정보는 제외해 주세요.")
    async def question(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 500]) -> None:
        """최근에 선택한 정책에 관한 후속 질문도 처리한다."""
        if not text.strip():
            await interaction.response.send_message("질문 내용을 입력해 주세요.", ephemeral=True)
            return
        await self.ask(interaction, "question", text.strip())

    async def reset(self, interaction: discord.Interaction) -> None:
        """요청한 사람의 현재 서버 세션만 삭제한다."""
        self.sessions.reset(session_key(interaction))
        await interaction.response.send_message("입력한 조건과 정책 선택을 삭제했어요.", ephemeral=True)


    async def send_private_answer(
        self, event: discord.Interaction, card: discord.Embed | list[discord.Embed],
        view: ui.View | None, session: Session,
        reply: discord.WebhookMessage | None = None,
    ) -> None:
        """제출한 사용자에게만 같은 답을 보여 주고 DM 수신이 막혀도 대화를 유지한다."""
        private_menu = PrivateMenu(
            self, session if isinstance(view, ResultView) else None,
            session=session, followups=getattr(view, "followups", []),
        )
        cards = {"embeds": card} if isinstance(card, list) else {"embed": card}
        try:
            room = await event.user.create_dm()
            await room.send(**cards, view=view or DirectMenu(self))
        except discord.HTTPException:
            note = "DM을 보낼 수 없어요. 이곳에서 비공개로 계속 질문할 수 있어요."
        else:
            self.opened_dms.add(event.user.id)
            note = "개인 DM에서도 대화를 이어갈 수 있어요."
        await update_answer(event, reply, content=note, **cards, view=private_menu)

    async def ask(
        self, event: discord.Interaction | discord.Message, action: Action, question: str, policy: Policy | None = None,
        *, private_chat: bool = False,
    ) -> None:
        """일반 메시지와 버튼이 같은 정책을 기억하고 최신 결과에만 답하게 한다."""
        key = (None, event.author.id) if isinstance(event, discord.Message) else session_key(event, private_chat=private_chat)
        session = self.sessions.touch(key)
        session.request_no += 1
        request_no = session.request_no
        if action == "recommend":
            session.results.clear()
            session.selected = None
            session.revision = uuid4().hex
        context = policy or session.selected
        request = BotRequest(
            action=action, question=question, user_profile=session.profile,
            policy_id=context.policy_id if context else None,
            source=context.source if context else None,
        )
        reply = None
        if isinstance(event, discord.Interaction):
            if event.type is discord.InteractionType.modal_submit:
                # 모달 제출을 먼저 완료하고, 공개 시작 메시지와 별개의 비공개 응답만 갱신한다.
                await event.response.defer(thinking=False)
                reply = await event.followup.send(
                    "입력을 접수했어요. 정책 정보를 확인하고 있어요.",
                    ephemeral=event.guild_id is not None, wait=True,
                )
            else:
                await event.response.defer(ephemeral=event.guild_id is not None, thinking=True)
        response = await get_answer(self.backend, request)
        if self.sessions.find(key) is not session or request_no != session.request_no:
            if isinstance(event, discord.Interaction):
                await update_answer(event, reply, content=SESSION_EXPIRED)
            return
        session.followups = response.followups
        if response.status == "out_of_scope":
            if isinstance(event, discord.Message):
                await event.channel.send(OUT_OF_SCOPE)
            else:
                await update_answer(event, reply, content=OUT_OF_SCOPE)
                if private_chat:
                    try:
                        room = await event.user.create_dm()
                        await room.send(OUT_OF_SCOPE)
                    except discord.HTTPException:
                        pass  # 서버의 비공개 응답은 이미 보냈다.
            return
        view = None
        recommendation = action == "recommend" or "match_notices" in response.used_tools
        detail = not recommendation and len(response.policies) == 1
        if response.status == "success" and response.policies:
            if detail:
                session.selected = policy or response.policies[0]
                view = FollowupView(self, session, response.followups) if response.followups else None
            else:
                session.selected = None
                session.results = response.policies
                session.revision = uuid4().hex
                view = ResultView(self, session, response.followups)
        card: discord.Embed | list[discord.Embed]
        if recommendation and response.status == "success" and response.policies:
            card = render_recommendation(response, demo=self.demo)
        elif key[0] is None and self.demo and detail and response.status == "success":
            card = demo_detail(response.policies[0], question)
            append_followups(card, response.followups)
        else:
            card = render(response, demo=self.demo, detail=detail)
        if key[0] is None and response.status in {"need_input", "empty"}:
            view = DirectMenu(self)
        cards = {"embeds": card} if isinstance(card, list) else {"embed": card}
        if isinstance(event, discord.Message):
            await event.channel.send(**cards, view=view)
        elif private_chat:
            await self.send_private_answer(event, card, view, session, reply)
        else:
            await update_answer(event, reply, content=None, **cards, view=view)


async def demo() -> None:
    """Discord 접속 없이 추천 카드와 첫 번째 상세 카드를 출력한다."""
    backend = DemoBackend()
    profile = UserProfile(age=26, region="서울 마포구", employment="미취업", interest="전체")
    request = BotRequest(action="recommend", question="정책 추천", user_profile=profile)
    result = await get_answer(backend, request)
    first = result.policies[0]
    detail = await get_answer(backend, BotRequest(
        action="detail", question="신청 방법", policy_id=first.policy_id, source=first.source,
    ))
    for card in (render(result, demo=True, detail=False), render(detail, demo=True, detail=True)):
        print(card.title, card.description, sep="\n")
        for item in card.fields:
            print(item.name, item.value, sep="\n")
        print(card.footer.text, "\n")


@contextmanager
def bot_instance(token: str) -> Iterator[None]:
    """같은 로컬 계정의 동일 봇은 미리보기와 일반 모드를 합쳐 한 번만 연결한다."""
    identity = hashlib.sha256(token.split(".")[0].encode()).hexdigest()[:24]
    path = Path(tempfile.gettempdir()) / f"sesac-discord-{identity}.lock"
    # 파일 존재가 아닌 OS 잠금을 사용하므로 비정상 종료 후에도 다시 실행할 수 있다.
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("이미 같은 봇이 실행 중이거나 잠금을 얻을 수 없습니다. 기존 봇을 먼저 종료하세요.") from error
        yield


def main() -> None:
    """시연만 실행하거나 설정된 팀 백엔드로 Discord에 접속한다."""
    parser = argparse.ArgumentParser(description="청년 맞춤 지원정보 Discord 봇")
    parser.add_argument("--demo", action="store_true", help="토큰 없이 시연 카드 확인")
    parser.add_argument("--dm-preview", action="store_true", help="앱 소유자의 DM만 처리하고 서버 명령은 그대로 유지")
    parser.add_argument("--welcome", action="store_true", help="미리보기 시작 시 소유자에게 대화 메뉴 한 번 전송")
    parser.add_argument("--launcher-channel", type=int, help="기존 1:1 버튼을 특정 채널에서만 처리할 때 지정")
    parser.add_argument("--post-launcher", action="store_true", help="지정 채널에 대화 버튼을 게시")
    parser.add_argument("--activity", action="store_true", help="Discord Activity 웹 화면과 채널 실행 버튼을 함께 켜기")
    parser.add_argument("--activity-setup", action="store_true", help="OAuth 비밀키를 이 PC의 일회성 입력 화면에서 받기")
    parser.add_argument("--backend", choices=("mock", "graph"), default="mock", help="백엔드 선택")
    args = parser.parse_args()
    if args.welcome and not args.dm_preview:
        parser.error("--welcome은 --dm-preview와 함께 사용해 주세요.")
    if args.activity_setup and not args.activity:
        parser.error("--activity-setup은 --activity와 함께 사용해 주세요.")
    if args.demo:
        asyncio.run(demo())
        return

    env = Path(__file__).resolve().with_name(".env")
    if env.is_file():
        load_dotenv(env)
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        parser.error("DISCORD_BOT_TOKEN을 설정하거나 --demo로 실행해 주세요.")
    guild = os.getenv("DISCORD_GUILD_ID", "").strip()
    if guild and (not guild.isdecimal() or len(guild) > 20 or int(guild) <= 0):
        parser.error("DISCORD_GUILD_ID에는 테스트 서버의 숫자 ID를 입력해 주세요.")
    if args.post_launcher and (not args.launcher_channel or not guild):
        parser.error("버튼을 게시하려면 DISCORD_GUILD_ID와 --launcher-channel을 지정해 주세요.")
    if args.activity and not (args.post_launcher and args.launcher_channel and guild):
        parser.error("Activity는 --post-launcher, --launcher-channel, DISCORD_GUILD_ID와 함께 실행해 주세요.")
    if args.activity and not (os.getenv("ACTIVITY_CLIENT_ID", "").strip()
                              and (os.getenv("ACTIVITY_CLIENT_SECRET", "").strip() or args.activity_setup)):
        parser.error("Activity OAuth 연결을 위해 ACTIVITY_CLIENT_ID와 ACTIVITY_CLIENT_SECRET을 설정해 주세요.")
    if args.launcher_channel is not None and args.launcher_channel <= 0:
        parser.error("--launcher-channel에 채널의 숫자 ID를 입력해 주세요.")
    backend: Backend = DemoBackend()
    if args.backend == "graph":
        try:
            from graph import graph
        except ModuleNotFoundError as error:
            if error.name == "graph":
                parser.error("현재 브랜치에 graph.py가 없습니다. 팀 그래프가 포함된 브랜치인지 확인해 주세요.")
            parser.error(f"그래프 모듈 {error.name}을 찾지 못했습니다. uv sync --locked로 설치 상태를 확인해 주세요.")
        except ImportError as error:
            parser.error(f"그래프 모듈 {error.name or 'graph'}을 불러올 수 없습니다. 모듈의 버전과 정의를 확인해 주세요.")
        if not callable(getattr(graph, "ainvoke", None)):
            parser.error("graph.ainvoke가 필요합니다.")
        backend = graph
    client = YouthBot(
        backend, int(guild) if guild else None, dm_preview=args.dm_preview, welcome=args.welcome,
        launcher_channel=args.launcher_channel, post_launcher=args.post_launcher, activity_enabled=args.activity,
    )
    try:
        with bot_instance(token):
            if args.activity:
                from activity_server import run_activity_bot

                if not logging.getLogger().handlers:
                    discord.utils.setup_logging(stream=sys.stdout)
                asyncio.run(run_activity_bot(client, token, backend, setup=args.activity_setup))
            else:
                client.run(token)
    except RuntimeError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
