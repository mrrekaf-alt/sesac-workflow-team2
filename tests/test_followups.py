"""실제 정책 항목에 맞는 후속 질문과 사용자별 번호 선택을 검증한다."""

import unittest
from unittest.mock import AsyncMock, Mock

import discord

from bot import DemoBackend, FollowupButton, PrivateMenu, SESSION_EXPIRED, YouthBot
from followups import suggest_followups
from schema import BotResponse, Policy, UserProfile


def interaction(user: int = 11) -> Mock:
    """현재 사용자의 DM 버튼 클릭을 네트워크 없이 만든다."""
    event = Mock(spec=discord.Interaction)
    event.user = Mock(id=user)
    event.guild_id = None
    event.response = AsyncMock()
    event.edit_original_response = AsyncMock()
    return event


def message(text: str) -> Mock:
    """DM의 일반 텍스트 입력과 응답 채널을 만든다."""
    event = Mock(spec=discord.Message, guild=None, content=text)
    event.author = Mock(id=11, bot=False)
    event.channel = Mock(spec=discord.DMChannel, send=AsyncMock())
    return event


class FollowupTests(unittest.TestCase):
    """없는 정보를 질문으로 제안하거나 다른 정책과 연결하지 않는지 확인한다."""

    def test_real_fields_and_explicit_absence(self) -> None:
        """기한 미확인은 제외하고 서류의 해당없음은 답할 수 있는 항목으로 쓴다."""
        policy = Policy(policy_id="p1", title="응시료 지원", source="공식 자료",
                        application="큐넷에서 신청", documents="해당없음", deadline="일정 확인 필요")
        choices = suggest_followups(BotResponse(status="success", answer="지원 안내", policies=[policy]))
        self.assertEqual(len(choices), 2)
        self.assertTrue(any("구비서류" in c.question for c in choices))
        self.assertTrue(any("신청하나요" in c.question for c in choices))
        self.assertFalse(any("기간" in c.question or "선정 기준" in c.question for c in choices))
        self.assertTrue(all(c.policy_id == "p1" and c.source == "공식 자료" for c in choices))

    def test_three_distinct_policy_choices(self) -> None:
        """여러 정책의 질문 세 개가 실제로 연결된 각각의 항목만 묻는다."""
        policies = [
            Policy(policy_id="p1", title="첫 정책", eligibility="만 19~34세"),
            Policy(policy_id="p2", title="둘째 정책", application="온라인 신청"),
            Policy(policy_id="p3", title="셋째 정책", documents="신분증"),
        ]
        choices = suggest_followups(BotResponse(status="success", answer="추천", policies=policies))
        self.assertEqual([c.policy_id for c in choices], ["p1", "p2", "p3"])
        self.assertEqual(len({c.question for c in choices}), 3)
        self.assertIn("지원 대상", choices[0].question)
        self.assertIn("신청하나요", choices[1].question)
        self.assertIn("구비서류", choices[2].question)

    def test_failed_or_empty_responses_have_no_choices(self) -> None:
        """범위 밖, 조회 장애와 근거 없는 정책에는 선택지를 만들지 않는다."""
        policy = Policy(policy_id="p1", title="정책", application="온라인 신청")
        for status in ("error", "out_of_scope", "empty", "need_input"):
            with self.subTest(status=status):
                self.assertEqual(suggest_followups(BotResponse(status=status, answer="안내", policies=[policy])), [])
        self.assertEqual(suggest_followups(BotResponse(
            status="success", answer="안내", policies=[Policy(policy_id="p2", title="항목 없음")])), [])

    def test_previous_question_is_not_immediately_repeated(self) -> None:
        """다른 근거 항목이 충분하면 방금 선택한 질문은 다음 세 개에서 제외한다."""
        policy = Policy(policy_id="p1", title="정책", eligibility="청년", application="온라인",
                        documents="해당없음", benefit="응시료 지원")
        response = BotResponse(status="success", answer="안내", policies=[policy])
        previous = suggest_followups(response)[0].question
        self.assertNotIn(previous, [c.question for c in suggest_followups(response, previous)])


class FollowupButtonTests(unittest.IsolatedAsyncioTestCase):
    """번호 선택에 올바른 정책과 사용자의 최신 세션을 사용한다."""

    async def asyncSetUp(self) -> None:
        """실제 명령 처리기와 임시 백엔드로 추천 결과를 만든다."""
        self.bot = YouthBot(DemoBackend())
        self.addAsyncCleanup(self.bot.close)
        self.session = self.bot.sessions.touch((None, 11))
        self.session.profile = UserProfile(age=26, region="서울 마포구", employment="미취업", interest="전체")
        self.event = message("추천")
        await self.bot.ask(self.event, "recommend", "추천")
        self.view = self.event.channel.send.await_args.kwargs["view"]

    async def test_button_uses_its_policy(self) -> None:
        """추천의 2번 질문이 첫 정책으로 바뀌지 않고 해당 정책을 조회한다."""
        button = [item for item in self.view.children if isinstance(item, FollowupButton)][1]
        expected = button.choice.policy_id
        event = interaction()
        await button.callback(event)
        self.assertEqual(self.session.selected.policy_id, expected)
        self.assertIn("주거비", event.edit_original_response.await_args.kwargs["embed"].title)
        self.assertEqual(len(self.session.followups), 3)

    async def test_other_user_and_old_buttons_are_blocked(self) -> None:
        """다른 사용자와 새 답변 뒤의 이전 선택지는 실행하지 않는다."""
        button = next(item for item in self.view.children if isinstance(item, FollowupButton))
        self.bot.ask = AsyncMock()
        other = interaction(user=12)
        await button.callback(other)
        other.response.send_message.assert_awaited_once_with(SESSION_EXPIRED, ephemeral=True)
        self.session.request_no += 1
        old = interaction()
        await button.callback(old)
        old.response.send_message.assert_awaited_once_with(SESSION_EXPIRED, ephemeral=True)
        self.bot.ask.assert_not_awaited()

    async def test_number_text_uses_latest_questions(self) -> None:
        """2번 텍스트를 현재 질문과 정책 ID로 변환해 백엔드로 보낸다."""
        expected = self.session.followups[1]
        self.bot.backend = Mock(ainvoke=AsyncMock(side_effect=DemoBackend().ainvoke))
        await self.bot.on_message(message("2번"))
        payload = self.bot.backend.ainvoke.await_args.args[0]
        self.assertEqual((payload["question"], payload["policy_id"]), (expected.question, expected.policy_id))

    async def test_private_buttons_use_private_session(self) -> None:
        """서버의 비공개 번호 버튼도 DM과 공유하는 본인 세션에만 연결된다."""
        menu = PrivateMenu(self.bot, self.session, session=self.session, followups=self.session.followups)
        button = next(item for item in menu.children if isinstance(item, FollowupButton))
        self.bot.ask = AsyncMock()
        event = interaction()
        event.guild_id = 99
        await button.callback(event)
        self.assertTrue(self.bot.ask.await_args.kwargs["private_chat"])

    async def test_out_of_scope_clears_numeric_choices(self) -> None:
        """범위 밖 답변 뒤에는 예전 질문 번호를 재사용하지 않는다."""
        await self.bot.on_message(message("제가 선정됐나요?"))
        self.assertEqual(self.session.followups, [])
        numeric = message("1")
        await self.bot.on_message(numeric)
        self.assertIn("최근 답변", numeric.channel.send.await_args.args[0])
