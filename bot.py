"""청년 맞춤 지원정보 봇.

uv run bot.py --demo         토큰과 인터넷 없이 추천과 상세 카드 확인
uv run bot.py                시연용 데이터로 Discord 실행
uv run bot.py --backend graph    팀의 graph.py가 graph.ainvoke를 제공할 때 사용

DISCORD_BOT_TOKEN은 서버 환경변수 또는 로컬 .env에서만 읽는다.
DISCORD_GUILD_ID를 설정하면 해당 테스트 서버에만 명령을 등록한다.
"""

import argparse
import asyncio
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, get_args
from uuid import uuid4

import discord
from discord import app_commands, ui
from discord.ext import tasks
from dotenv import load_dotenv

from schema import (
    Action,
    BotRequest,
    BotResponse,
    Employment,
    Interest,
    Policy,
    UserProfile,
)

SESSION_TTL = 30 * 60
REQUEST_TIMEOUT = 30
SESSION_EXPIRED = "세션이 만료되었거나 결과가 바뀌었어요. /추천 또는 /질문을 다시 사용해 주세요."
OUT_OF_SCOPE = (
    "공개 자료에서 답을 찾지 못했어요. 지원금 선정 여부는 신청한 기관에서, "
    "청약 당첨 여부는 청약홈에서 확인해 주세요."
)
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
                return {"status": "need_input", "answer": "/정보입력으로 조건을 먼저 알려 주세요."}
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
            "demo-job": ("취업", "면접", "구직"),
            "demo-home": ("주거", "월세"),
            "demo-welfare": ("복지", "생활비"),
        }
        policy = next((p for p in self.policies if any(k in text for k in keywords[p.policy_id])), None)
        related = any(k in text for k in ("신청", "기간", "서류", "대상", "자격", "기한", "마감", "혜택"))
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
            return BotResponse.model_validate(raw)
    except TimeoutError:
        return BotResponse(status="error", answer="조회가 지연되고 있어요. 잠시 후 다시 시도해 주세요.")
    except (ValueError, TypeError, OSError, RuntimeError, LookupError):
        # 응답 원문과 예외에는 사용자 입력이 포함될 수 있다.
        return BotResponse(status="error", answer="정책 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")


def session_key(interaction: discord.Interaction) -> SessionKey:
    """다른 서버의 프로필이나 대화가 섞이지 않도록 구분한다."""
    return interaction.guild_id, interaction.user.id


def clip(text: str, limit: int) -> str:
    """Discord 카드의 글자 수 제한을 지키면서 말줄임을 표시한다."""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def render(response: BotResponse, *, demo: bool, detail: bool) -> discord.Embed:
    """추천·상세·안내를 같은 비공개 카드 형식으로 구성한다."""
    headings = {
        "success": "지원 정책 상세" if detail else "나에게 맞는 지원 정책",
        "need_input": "추가 정보가 필요해요", "empty": "조건에 맞는 결과가 없어요",
        "out_of_scope": "공개 자료에서 찾지 못했어요", "error": "다시 시도해 주세요",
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


class ModalSelect(ui.Select):
    """모달에서 허용되지 않는 메시지용 옵션을 제외한다."""

    def to_component_dict(self) -> dict:
        """모달의 선택 메뉴에는 disabled 필드를 보내지 않는다."""
        data = super().to_component_dict()
        data.pop("disabled", None)
        return data


class ProfileModal(ui.Modal, title="나의 지원 조건"):
    """개인 조건을 공개 채팅에 남기지 않고 입력받는다."""

    def __init__(self, bot: "YouthBot", revision: str) -> None:
        """연령·지역 입력란과 두 가지 선택 메뉴를 만든다."""
        super().__init__(timeout=300)
        self.bot = bot
        self.revision = revision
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
        key = session_key(interaction)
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
                "만 나이는 숫자로, 지역은 ‘서울 마포구’처럼 입력해 주세요. /정보입력으로 다시 시도할 수 있어요.",
                ephemeral=True,
            )
            return
        session.profile = profile
        session.selected = None
        session.results.clear()
        await self.bot.ask(interaction, "recommend", "내 조건에 맞는 정책을 추천해 주세요.")


class ResultView(ui.View):
    """정책 정보는 세션에만 두고 메뉴에는 순번만 넣는다."""

    def __init__(self, bot: "YouthBot", session: Session) -> None:
        """이 추천을 만든 세션에서만 사용할 수 있는 메뉴를 만든다."""
        super().__init__(timeout=900)
        self.bot = bot
        self.revision = session.revision
        self.menu = ui.Select(
            placeholder="정책을 선택하면 상세 내용을 보여 드려요",
            options=[discord.SelectOption(label=clip(p.title, 100), value=str(i))
                     for i, p in enumerate(session.results)],
        )
        self.menu.callback = self.choose
        self.add_item(self.menu)

    async def choose(self, interaction: discord.Interaction) -> None:
        """이전 결과나 다른 사용자의 선택을 거절하고 해당 정책을 조회한다."""
        session = self.bot.sessions.find(session_key(interaction))
        if not session or session.revision != self.revision:
            await interaction.response.send_message(SESSION_EXPIRED, ephemeral=True)
            return
        if not self.menu.values or self.menu.values[0] not in {str(i) for i in range(len(session.results))}:
            await interaction.response.send_message(SESSION_EXPIRED, ephemeral=True)
            return
        policy = session.results[int(self.menu.values[0])]
        await self.bot.ask(interaction, "detail", "지원 조건과 신청 방법을 알려 주세요.", policy)


class YouthBot(discord.Client):
    """메시지 본문을 읽지 않고 슬래시 명령과 비공개 응답만 사용한다."""

    def __init__(self, backend: Backend, guild_id: int | None = None) -> None:
        """백엔드와 명령을 연결한다."""
        super().__init__(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none())
        self.backend = backend
        self.guild_id = guild_id
        self.sessions = Sessions()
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
        """지정된 테스트 서버 또는 전체에 이 봇의 명령을 등록한다."""
        guild = discord.Object(id=self.guild_id) if self.guild_id else None
        if guild:
            self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        self.cleanup.start()

    @tasks.loop(minutes=1)
    async def cleanup(self) -> None:
        """만료된 사용자 데이터를 주기적으로 제거한다."""
        self.sessions.purge()

    async def close(self) -> None:
        """봇을 종료할 때 세션과 정리 작업을 해제한다."""
        self.cleanup.cancel()
        self.sessions.items.clear()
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


    async def ask(
        self, interaction: discord.Interaction, action: Action, question: str, policy: Policy | None = None
    ) -> None:
        """먼저 비공개로 접수한 뒤 최신 요청에 대해서만 결과를 보낸다."""
        key = session_key(interaction)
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
        await interaction.response.defer(ephemeral=True, thinking=True)
        response = await get_answer(self.backend, request)
        if self.sessions.find(key) is not session or request_no != session.request_no:
            await interaction.edit_original_response(content=SESSION_EXPIRED)
            return
        view = None
        detail = action != "recommend" and len(response.policies) == 1
        if response.status == "success" and response.policies:
            if detail:
                session.selected = policy or response.policies[0]
            else:
                session.results = response.policies
                session.revision = uuid4().hex
                view = ResultView(self, session)
        card = render(response, demo=self.demo, detail=detail)
        await interaction.edit_original_response(embed=card, view=view)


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


def main() -> None:
    """시연만 실행하거나 설정된 팀 백엔드로 Discord에 접속한다."""
    parser = argparse.ArgumentParser(description="청년 맞춤 지원정보 Discord 봇")
    parser.add_argument("--demo", action="store_true", help="토큰 없이 시연 카드 확인")
    parser.add_argument("--backend", choices=("mock", "graph"), default="mock", help="백엔드 선택")
    args = parser.parse_args()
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
    backend: Backend = DemoBackend()
    if args.backend == "graph":
        try:
            from graph import graph
        except ImportError:
            parser.error("graph.py의 graph 객체와 의존성을 확인해 주세요.")
        if not callable(getattr(graph, "ainvoke", None)):
            parser.error("graph.ainvoke가 필요합니다.")
        backend = graph
    client = YouthBot(backend, int(guild) if guild else None)
    client.run(token)


if __name__ == "__main__":
    main()
