"""실제 Discord, 정책 API, 모델 연결 없이 입력부터 응답까지 검증한다."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

import discord
from pydantic import ValidationError

from bot import SESSION_TTL, DemoBackend, YouthBot, get_answer, render
from schema import BotRequest, BotResponse, Policy, UserProfile


def interaction(user: int = 11, guild: int = 99) -> Mock:
    """Discord 네트워크 요청 부분만 대역으로 바꾼다."""
    event = Mock(spec=discord.Interaction)
    event.user = Mock(id=user)
    event.guild_id = guild
    event.response = AsyncMock()
    event.edit_original_response = AsyncMock()
    return event


class BotTests(unittest.IsolatedAsyncioTestCase):
    """실제 명령 처리기와 디스코드 UI에서 세션 분리와 응답 형식을 확인한다."""

    async def asyncSetUp(self) -> None:
        """사례마다 새 봇을 준비한다."""
        self.bot = YouthBot(DemoBackend())
        self.addAsyncCleanup(self.bot.close)

    async def submit(self, age: str = "26", employment: str = "미취업", interest: str = "전체") -> Mock:
        """모달 전송 데이터와 같은 구조로 실제 입력 처리기를 실행한다."""
        event = interaction()
        await self.bot.recommend(event)
        modal = event.response.send_modal.await_args.args[0]
        components = modal.to_dict()["components"]
        for label, value in zip(components, (age, "서울 마포구", employment, interest), strict=True):
            component = label["component"]
            if component["type"] == 4:
                component["value"] = value
            else:
                self.assertNotIn("disabled", component)
                component["values"] = [value]
        submitted = interaction()
        modal._refresh(submitted, components, {})
        await modal.on_submit(submitted)
        return submitted

    async def test_commands(self) -> None:
        """다섯 가지 명령과 비공개 시작 안내를 확인한다."""
        self.assertEqual({cmd.name for cmd in self.bot.tree.get_commands()}, {"시작", "정보입력", "추천", "질문", "초기화"})
        event = interaction()
        await self.bot.help_command(event)
        self.assertTrue(event.response.send_message.await_args.kwargs["ephemeral"])

    async def test_recommend_detail_followup(self) -> None:
        """추천 목록에서 고른 정책을 후속 질문에서도 사용한다."""
        event = await self.submit()
        event.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        result = event.edit_original_response.await_args.kwargs
        self.assertEqual(len(result["embed"].fields), 3)
        self.assertIn("시연용", result["embed"].title)
        menu = result["view"].menu
        pick = interaction()
        menu._refresh_state(pick, {"values": ["1"]})
        await menu.callback(pick)
        self.assertIn("주거비", pick.edit_original_response.await_args.kwargs["embed"].fields[0].name)
        followup = interaction()
        await self.bot.question(followup, "필요한 서류는?")
        self.assertIn("임대차계약서", followup.edit_original_response.await_args.kwargs["embed"].fields[0].value)

    async def test_bad_profile(self) -> None:
        """잘못된 연령이나 상세 주소를 저장하지 않는다."""
        event = await self.submit(age="-1")
        self.assertTrue(event.response.send_message.await_args.kwargs["ephemeral"])
        self.assertIsNone(self.bot.sessions.find((99, 11)).profile)
        for region in ["중구", "서울 중구 123번지"]:
            with self.assertRaises(ValidationError):
                UserProfile(age=26, region=region, employment="미취업", interest="전체")

    async def test_empty(self) -> None:
        """추천할 시연 자료가 없을 때 빈 선택 메뉴를 만들지 않는다."""
        event = await self.submit(employment="재직", interest="취업")
        result = event.edit_original_response.await_args.kwargs
        self.assertIsNone(result["view"])
        self.assertIn("없어요", result["embed"].title)

    async def test_mock_boundaries(self) -> None:
        """나이 경계와 이름이 같은 구를 시·도로 구분하고 관심 분야도 반영한다."""
        for age, region, interest, expected in [
            (34, "서울 중구", "전체", ["demo-job", "demo-home", "demo-welfare"]),
            (35, "서울 중구", "전체", ["demo-home", "demo-welfare"]),
            (35, "부산 중구", "전체", ["demo-welfare"]),
            (26, "서울 마포구", "주거", ["demo-home"]),
            (18, "서울 마포구", "전체", []),
        ]:
            with self.subTest(age=age, region=region, interest=interest):
                profile = UserProfile(age=age, region=region, employment="미취업", interest=interest)
                req = BotRequest(action="recommend", question="추천", user_profile=profile)
                reply = await get_answer(self.bot.backend, req)
                self.assertEqual([p.policy_id for p in reply.policies], expected)
                self.assertEqual(reply.status, "success" if expected else "empty")

    async def test_scope_and_direct_question(self) -> None:
        """개인 조건 없이도 특정 정책이나 문서 밖 질문에 답한다."""
        for user, (question, expected) in enumerate([
            ("주거비 신청 방법", "지원 정책 상세"),
            ("신청 방법은?", "추가 정보"),
            ("제가 이번 지원금에 선정됐나요?", "공개 자료"),
            ("제 청약 당첨 결과는?", "공개 자료"),
        ], start=1):
            event = interaction(user=user)
            await self.bot.question(event, question)
            self.assertIn(expected, event.edit_original_response.await_args.kwargs["embed"].title)

    async def test_isolation_expiry_and_reset(self) -> None:
        """다른 사람, 다른 서버, 초기화 이전 결과는 재사용할 수 없다."""
        view = (await self.submit()).edit_original_response.await_args.kwargs["view"]
        for event in (interaction(user=12), interaction(guild=98)):
            await view.choose(event)
            self.assertTrue(event.response.send_message.await_args.kwargs["ephemeral"])
        other = self.bot.sessions.touch((99, 12))
        await self.bot.reset(interaction())
        self.assertIsNone(self.bot.sessions.find((99, 11)))
        self.assertIs(self.bot.sessions.find((99, 12)), other)
        await self.submit()
        stale = interaction()
        await view.choose(stale)
        stale.edit_original_response.assert_not_awaited()
        stale.response.send_message.assert_awaited_once()
        other.updated -= SESSION_TTL
        self.bot.sessions.purge()
        self.assertIsNone(self.bot.sessions.find((99, 12)))

    async def test_reset_during_request(self) -> None:
        """늦게 완료된 백엔드 응답이 지운 세션을 되살리지 않는다."""
        started, release = asyncio.Event(), asyncio.Event()

        async def wait_for_reply(payload: dict) -> dict:
            """초기화 이후까지 백엔드 응답을 지연한다."""
            started.set()
            await release.wait()
            return {"status": "success", "answer": "이전 결과"}

        self.bot.backend = Mock(ainvoke=wait_for_reply)
        event = interaction()
        task = asyncio.create_task(self.bot.question(event, "신청 방법"))
        await asyncio.wait_for(started.wait(), timeout=2)
        await self.bot.reset(interaction())
        release.set()
        await task
        self.assertIsNone(self.bot.sessions.find((99, 11)))
        self.assertNotIn("embed", event.edit_original_response.await_args.kwargs)

    async def test_backend_contract(self) -> None:
        """백엔드로 Discord ID가 전달되지 않고 잘못된 응답은 안내로 바뀐다."""
        req = BotRequest(action="question", question="지원 조건")
        backend = Mock(ainvoke=AsyncMock(return_value={"status": "success", "answer": "응답"}))
        self.assertEqual((await get_answer(backend, req)).answer, "응답")
        sent = backend.ainvoke.await_args.args[0]
        self.assertEqual(set(sent), {"action", "question", "user_profile", "source", "policy_id"})
        backend.ainvoke.return_value = {"unexpected": "잘못된 형식"}
        self.assertEqual((await get_answer(backend, req)).status, "error")
        backend.ainvoke.side_effect = TimeoutError
        self.assertIn("지연", (await get_answer(backend, req)).answer)

    async def test_graph_answer(self) -> None:
        """실제 그래프와 같은 형태의 응답에서 출처와 실행 기록을 표시한다."""
        self.bot.backend = Mock(ainvoke=AsyncMock(return_value={
            "status": "success", "answer": "테스트 안내 [문단 1]",
            "policies": [{"policy_id": "sample", "title": "가상 사업",
                          "source": "테스트", "source_url": "https://example.org/sample",
                          "collected_at": "2026-12-23T10:00:00+09:00"}],
            "visited_nodes": ["검색", "검증"], "used_tools": ["check_deadline"],
        }))
        event = interaction()
        await self.bot.question(event, "마감일은?")
        card = event.edit_original_response.await_args.kwargs["embed"]
        self.assertIn("[문단 1]", card.description)
        self.assertIn("https://example.org/sample", card.fields[0].value)
        self.assertIn("수집 2026-12-23", card.fields[0].value)
        self.assertIn("검색 → 검증", card.footer.text)
        self.assertIn("check_deadline", card.footer.text)
        self.assertNotIn("시연용", card.title)

    def test_card_limits(self) -> None:
        """긴 모델 출력도 디스코드 카드 제한을 넘지 않는다."""
        policy = Policy(policy_id="예시", title="제목", benefit="혜택" * 2000, deadline="기간" * 1000)
        result = BotResponse(status="success", answer="응답" * 5000, policies=[policy] * 3)
        card = render(result, demo=False, detail=False)
        self.assertLessEqual(len(card), 6000)
        self.assertTrue(all(len(item.value) <= 1024 for item in card.fields))
        self.assertNotIn("시연용", card.title)
