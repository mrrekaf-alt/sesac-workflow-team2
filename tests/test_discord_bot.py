"""실제 Discord, 정책 API, 모델 연결 없이 입력부터 응답까지 검증한다."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

import discord
from pydantic import ValidationError

from bot import (
    ActivityLauncher, bot_instance, SESSION_TTL, ChannelLauncher, DemoBackend,
    YouthBot, get_answer, render, render_recommendation,
)
from schema import BotRequest, BotResponse, Policy, UserProfile


def interaction(user: int = 11, guild: int | None = 99) -> Mock:
    """Discord 네트워크 요청 부분만 대역으로 바꾼다."""
    event = Mock(spec=discord.Interaction)
    event.user = Mock(id=user)
    event.guild_id = guild
    event.type = discord.InteractionType.component
    event.response = AsyncMock()
    event.response.is_done = Mock(return_value=False)
    event.edit_original_response = AsyncMock()
    reply = Mock(spec=discord.WebhookMessage, edit=AsyncMock())
    event.followup = Mock(send=AsyncMock(return_value=reply))
    return event


def direct_message(text: str, user: int = 11) -> Mock:
    """1:1 메시지와 응답 대상을 Discord 연결 없이 구성한다."""
    message = Mock(spec=discord.Message, guild=None, content=text)
    message.author = Mock(id=user, bot=False)
    message.channel = Mock(spec=discord.DMChannel)
    message.channel.send = AsyncMock()
    return message


class DirectTests(unittest.IsolatedAsyncioTestCase):
    """실제 미리보기 진입점에서 DM과 공개 명령의 분리를 확인한다."""

    async def asyncSetUp(self) -> None:
        """개인 소유 앱의 초기화와 첫 안내 전송을 재현한다."""
        self.bot = YouthBot(DemoBackend(), dm_preview=True, welcome=True)
        self.addAsyncCleanup(self.bot.close)
        self.room = Mock(id=42, send=AsyncMock())
        owner = Mock(id=11, create_dm=AsyncMock(return_value=self.room))
        app = Mock(team=None, owner=owner)
        with patch.object(YouthBot, "application", new_callable=PropertyMock, return_value=app), patch("builtins.print"):
            await self.bot.setup_hook()

    async def test_personal_preview(self) -> None:
        """서버, 다른 사용자, 봇, 단체 DM의 메시지에는 답하거나 조건을 저장하지 않는다."""
        self.assertTrue(self.bot.intents.dm_messages)
        self.assertFalse(self.bot.intents.guild_messages)
        self.assertFalse(self.bot.intents.message_content)
        self.assertFalse(hasattr(self.bot, "tree"))
        server, robot, group = [direct_message("월세") for _ in range(3)]
        server.guild = Mock()
        robot.author.bot = True
        group.channel = Mock(spec=discord.GroupChannel, send=AsyncMock())
        for message in [server, robot, group, direct_message("월세", user=12)]:
            await self.bot.on_message(message)
            message.channel.send.assert_not_awaited()
        self.assertEqual(self.bot.sessions.items, {})

    def launcher_event(self, user: int) -> Mock:
        """해당 사용자만의 DM을 가진 채널 버튼 클릭을 만든다."""
        self.bot.guild_id = 99
        self.bot.launcher_channel = 123
        event = interaction(user=user)
        event.user.bot = False
        event.channel_id = 123
        room = Mock(send=AsyncMock())
        event.user.create_dm = AsyncMock(return_value=room)
        return event

    async def submit_modal(self, event: Mock, values: tuple[str, ...]) -> Mock:
        """입력창의 실제 항목 순서와 형식에 맞춰 제출한다."""
        event.response.send_modal.assert_awaited_once()
        event.response.defer.assert_not_awaited()
        event.user.create_dm.assert_not_awaited()
        event.edit_original_response.assert_not_awaited()
        modal = event.response.send_modal.await_args.args[0]
        components = modal.to_dict()["components"]
        for label, value in zip(components, values, strict=True):
            component = label["component"]
            if component["type"] == 4:
                component["value"] = value
            else:
                component["values"] = [value]
        submitted = interaction(user=event.user.id)
        submitted.type = discord.InteractionType.modal_submit
        submitted.user = event.user
        modal._refresh(submitted, components, {})
        await modal.on_submit(submitted)
        submitted.response.defer.assert_awaited_once_with(thinking=False)
        submitted.followup.send.assert_awaited_once_with(
            "입력을 접수했어요. 정책 정보를 확인하고 있어요.", ephemeral=True, wait=True,
        )
        submitted.edit_original_response.assert_not_awaited()
        return submitted

    async def test_channel_entry(self) -> None:
        """채널에서 정보를 먼저 입력한 뒤 받은 추천과 상세 선택이 DM으로 이어진다."""
        view = ChannelLauncher(self.bot)
        self.assertTrue(view.is_persistent())
        for user, interest, policy in [(21, "주거", "demo-home"), (22, "취업", "demo-job")]:
            event = self.launcher_event(user)
            self.assertFalse(self.bot.allows_dm(user))
            await view.start.callback(event)
            modal = event.response.send_modal.await_args.args[0]
            self.assertEqual([label.text for label in modal.children],
                             ["만 나이", "거주 지역 · 상세 주소 제외", "취업 상태", "관심 분야"])
            submitted = await self.submit_modal(event, ("26", "서울 마포구", "미취업", interest))
            result = submitted.followup.send.return_value.edit.await_args.kwargs
            self.assertNotIn("https://", result["content"])
            send = event.user.create_dm.return_value.send
            send.assert_awaited_once()
            self.assertIs(send.await_args.kwargs["embeds"], result["embeds"])
            self.assertEqual(len(result["embeds"]), 3)
            self.assertIn(policy, result["embeds"][1].fields[0].value)
            self.assertEqual(len(result["embeds"][1].fields), 1)
            self.assertIn("질문", result["embeds"][2].title)
            menu = next(c for c in result["view"].children if isinstance(c, discord.ui.Select))
            self.assertIsNot(menu, send.await_args.kwargs["view"].menu)
            pick = self.launcher_event(user)
            menu._refresh_state(pick, {"values": ["0"]})
            await menu.callback(pick)
            pick.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
            self.assertIn(policy, pick.edit_original_response.await_args.kwargs["embed"].footer.text)
            self.assertTrue(self.bot.allows_dm(user))
            self.assertIsNone(self.bot.sessions.find((99, user)))
            msg = direct_message("필요한 서류는?", user)
            await self.bot.on_message(msg)
            msg.channel.send.assert_awaited_once()
            self.assertIn(policy, msg.channel.send.await_args.kwargs["embed"].footer.text)
            self.assertEqual(self.bot.sessions.find((None, user)).selected.policy_id, policy)
        self.assertEqual(self.bot.sessions.find((None, 21)).selected.policy_id, "demo-home")

    async def test_launcher_scope_and_dm_block(self) -> None:
        """다른 채널의 요청을 거절하고 DM 차단 시에는 비공개 질문을 제공한다."""
        view = ChannelLauncher(self.bot)
        other = self.launcher_event(23)
        other.channel_id = 321
        await view.start.callback(other)
        other.user.create_dm.assert_not_awaited()
        self.assertTrue(other.response.send_message.await_args.kwargs["ephemeral"])
        blocked = self.launcher_event(24)
        blocked.user.create_dm.side_effect = discord.Forbidden(Mock(status=403, reason="차단"), "전송 불가")
        await view.start.callback(blocked)
        submitted = await self.submit_modal(blocked, ("26", "서울 마포구", "미취업", "전체"))
        self.assertFalse(self.bot.allows_dm(24))
        result = submitted.followup.send.return_value.edit.await_args.kwargs
        self.assertIn("DM을 보낼 수 없어요", result["content"])
        self.assertEqual(len(result["embeds"]), 3)
        self.assertEqual(len(result["embeds"][1].fields), 3)
        self.assertIn("질문", result["embeds"][2].title)
        self.assertTrue(any(isinstance(c, discord.ui.Select) for c in result["view"].children))
        question = self.launcher_event(24)
        await result["view"].question.callback(question)
        follow = await self.submit_modal(question, ("월세 신청 방법은?",))
        self.assertIn("주민센터", follow.followup.send.return_value.edit.await_args.kwargs["embed"].description)
        edit = self.launcher_event(24)
        await result["view"].edit_profile.callback(edit)
        await self.submit_modal(edit, ("25", "부산 중구", "재직", "복지"))
        self.assertEqual(self.bot.sessions.find((None, 24)).profile.region, "부산 중구")
        await result["view"].clear.callback(self.launcher_event(24))
        self.assertIsNone(self.bot.sessions.find((None, 24)))

    async def test_buttons_to_text(self) -> None:
        """분야 버튼에서 이어지는 일반 메시지에는 마지막 정책의 서류를 보여 준다."""
        self.room.send.assert_awaited_once()
        view = self.room.send.await_args.kwargs["view"]
        self.assertTrue(view.is_persistent())
        self.assertFalse(await view.interaction_check(interaction()))
        self.assertFalse(await view.interaction_check(interaction(user=12, guild=None)))
        event = interaction(guild=None)
        self.assertTrue(await view.interaction_check(event))
        items = {item.label: item for item in view.children}
        await items["주거"].callback(event)
        self.assertIn("주거비", event.edit_original_response.await_args.kwargs["embed"].title)
        message = direct_message("필요한 서류는?")
        await self.bot.on_message(message)
        card = message.channel.send.await_args.kwargs["embed"]
        self.assertIn("임대차계약서", card.description)
        self.assertIn("시연용", card.footer.text)
        profile = interaction(guild=None)
        await items["맞춤 추천"].callback(profile)
        profile.response.send_modal.assert_awaited_once()
        await items["조건 초기화"].callback(interaction(guild=None))
        self.assertIsNone(self.bot.sessions.find((None, 11)))

    async def test_direct_conversation(self) -> None:
        """명령어 없이 대화를 시작하고 질문, 기한 확인, 세션 초기화까지 진행한다."""
        guild_session = self.bot.sessions.touch((99, 11))
        for text in ["안녕하세요!", "나에게 맞는 정책 추천해 줘"]:
            start = direct_message(text)
            await self.bot.on_message(start)
            self.assertTrue(start.channel.send.await_args.kwargs["view"].is_persistent())
        job = direct_message("면접 교통비도 지원돼?")
        await self.bot.on_message(job)
        self.assertIn("구직", job.channel.send.await_args.kwargs["embed"].title)
        followup = direct_message("언제까지야?")
        await self.bot.on_message(followup)
        self.assertIn("상시 접수", followup.channel.send.await_args.kwargs["embed"].description)
        await self.bot.on_message(direct_message("초기화"))
        self.assertIsNone(self.bot.sessions.find((None, 11)))
        self.assertIs(self.bot.sessions.find((99, 11)), guild_session)
        for text in ["", "가" * 501]:
            invalid = direct_message(text)
            await self.bot.on_message(invalid)
            self.assertIn("500자", invalid.channel.send.await_args.args[0])
        self.assertIsNone(self.bot.sessions.find((None, 11)))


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
        submitted.type = discord.InteractionType.modal_submit
        modal._refresh(submitted, components, {})
        await modal.on_submit(submitted)
        return submitted

    async def test_existing_launcher_after_restart(self) -> None:
        """기본 실행에서 예전 메시지의 버튼을 다시 게시하지 않고 정보 입력창을 연다."""
        self.bot.backend = Mock(ainvoke=AsyncMock())
        with patch.object(self.bot.tree, "sync", new_callable=AsyncMock), \
                patch.object(self.bot, "publish_launcher", new_callable=AsyncMock) as post:
            await self.bot.setup_hook()
            post.assert_not_awaited()
        buttons = [item for view in self.bot.persistent_views for item in view.children
                   if item.custom_id == "youth:open-dm:v1"]
        self.assertEqual(len(buttons), 1)
        event = interaction()
        event.user.bot = False
        event.channel_id = 123
        await buttons[0].callback(event)
        event.response.send_modal.assert_awaited_once()
        self.assertEqual(len(event.response.send_modal.await_args.args[0].children), 4)
        self.bot.backend.ainvoke.assert_not_awaited()
        for guild, channel in [(None, 123), (98, 123), (99, 456)]:
            self.bot.guild_id = 99
            self.bot.launcher_channel = 123
            blocked = interaction(guild=guild)
            blocked.channel_id = channel
            blocked.user.bot = False
            await buttons[0].callback(blocked)
            blocked.response.send_modal.assert_not_awaited()
            self.assertTrue(blocked.response.send_message.await_args.kwargs["ephemeral"])

    async def test_commands(self) -> None:
        """다섯 가지 명령과 비공개 시작 안내를 확인한다."""
        self.assertEqual({cmd.name for cmd in self.bot.tree.get_commands()}, {"시작", "정보입력", "추천", "질문", "초기화"})
        event = interaction()
        await self.bot.help_command(event)
        self.assertTrue(event.response.send_message.await_args.kwargs["ephemeral"])

    async def test_recommend_detail_followup(self) -> None:
        """추천 목록에서 고른 정책을 후속 질문에서도 사용한다."""
        event = await self.submit()
        event.response.defer.assert_awaited_once_with(thinking=False)
        event.followup.send.assert_awaited_once_with(
            "입력을 접수했어요. 정책 정보를 확인하고 있어요.", ephemeral=True, wait=True,
        )
        event.edit_original_response.assert_not_awaited()
        result = event.followup.send.return_value.edit.await_args.kwargs
        self.assertEqual(len(result["embeds"]), 3)
        self.assertEqual([card.title for card in result["embeds"]], [
            "[시연용] 1. 나에게 맞는 지원정책", "2. 추천 정책 3가지", "3. 이어서 궁금한 질문을 선택해 주세요",
        ])
        self.assertEqual(len(result["embeds"][1].fields), 3)
        self.assertTrue(all(f"{number}번." in result["embeds"][2].description for number in range(1, 4)))
        menu = result["view"].menu
        pick = interaction()
        menu._refresh_state(pick, {"values": ["1"]})
        await menu.callback(pick)
        self.assertIn("주거비", pick.edit_original_response.await_args.kwargs["embed"].fields[0].name)
        followup = interaction()
        await self.bot.question(followup, "필요한 서류는?")
        self.assertIn("임대차계약서", followup.edit_original_response.await_args.kwargs["embed"].fields[0].value)

    async def test_modal_is_acknowledged_before_slow_backend(self) -> None:
        """검색이 끝나지 않아도 입력창을 닫을 접수 응답을 먼저 보낸다."""
        submitted = interaction()
        submitted.type = discord.InteractionType.modal_submit
        started, release = asyncio.Event(), asyncio.Event()

        async def wait_for_reply(payload: dict) -> dict:
            """실제 외부 조회처럼 완료 전까지 결과를 돌려주지 않는다."""
            started.set()
            await release.wait()
            return {"status": "empty", "answer": "후보 없음"}

        self.bot.backend = Mock(ainvoke=wait_for_reply)
        task = asyncio.create_task(self.bot.ask(submitted, "recommend", "추천"))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            submitted.response.defer.assert_awaited_once_with(thinking=False)
            submitted.followup.send.assert_awaited_once()
            self.assertTrue(submitted.followup.send.await_args.kwargs["ephemeral"])
            submitted.followup.send.return_value.edit.assert_not_awaited()
            submitted.edit_original_response.assert_not_awaited()
        finally:
            release.set()
            await task
        self.assertIsNone(submitted.followup.send.return_value.edit.await_args.kwargs["content"])
        submitted.edit_original_response.assert_not_awaited()

    async def test_public_button_opens_profile_without_regional_launch(self) -> None:
        """지역 제한 계정에서도 실패할 Activity 요청 없이 본인용 조건 입력을 연다."""
        self.bot.guild_id, self.bot.launcher_channel = 99, 123
        event = interaction()
        event.channel_id, event.user.bot = 123, False
        event.response.launch_activity.side_effect = discord.Forbidden(
            Mock(status=403, reason="Forbidden"), {"code": 20060, "message": "지역 제한"},
        )
        self.bot.backend = Mock(ainvoke=AsyncMock())
        launcher = ActivityLauncher(self.bot)
        self.assertTrue(launcher.is_persistent())
        await launcher.launch(event)
        event.response.launch_activity.assert_not_awaited()
        event.response.send_modal.assert_awaited_once()
        self.assertTrue(event.response.send_modal.await_args.args[0].private_chat)
        self.assertIsNotNone(self.bot.sessions.find((None, event.user.id)))
        self.assertIsNone(self.bot.sessions.find((99, event.user.id)))
        self.bot.backend.ainvoke.assert_not_awaited()

    async def test_modal_scope_and_errors_never_edit_public_launcher(self) -> None:
        """문서 밖 안내나 조회 실패도 공개 시작 메시지 대신 별도 비공개 메시지에만 쓴다."""
        for status in ("out_of_scope", "error"):
            submitted = interaction()
            submitted.type = discord.InteractionType.modal_submit
            self.bot.backend = Mock(ainvoke=AsyncMock(return_value={"status": status, "answer": "안내"}))
            with self.subTest(status=status):
                await self.bot.ask(submitted, "question", "정책 질문")
                self.assertTrue(submitted.followup.send.await_args.kwargs["ephemeral"])
                submitted.followup.send.return_value.edit.assert_awaited_once()
                submitted.edit_original_response.assert_not_awaited()
                submitted.response.edit_message.assert_not_awaited()

    async def test_public_button_keeps_server_and_channel_limits(self) -> None:
        """공개용 진입 경로에서도 지정한 서버·채널과 실제 사용자를 확인한다."""
        self.bot.guild_id, self.bot.launcher_channel = 99, 123
        launcher = ActivityLauncher(self.bot)
        for guild, channel, robot in [(None, 123, False), (98, 123, False),
                                      (99, 456, False), (99, 123, True)]:
            blocked = interaction(guild=guild)
            blocked.channel_id, blocked.user.bot = channel, robot
            with self.subTest(guild=guild, channel=channel, robot=robot):
                await launcher.launch(blocked)
            blocked.response.send_modal.assert_not_awaited()
            blocked.response.launch_activity.assert_not_awaited()
            self.assertTrue(blocked.response.send_message.await_args.kwargs["ephemeral"])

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
        result = event.followup.send.return_value.edit.await_args.kwargs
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
        ], start=1):
            event = interaction(user=user)
            await self.bot.question(event, question)
            self.assertIn(expected, event.edit_original_response.await_args.kwargs["embed"].title)

    async def test_scope_message(self) -> None:
        """범위 밖 응답은 카드와 추가 설명 없이 문자 그대로 보낸다."""
        for question in ("제가 이번 지원금에 선정됐나요?", "제 청약 당첨 결과는?"):
            event = interaction()
            await self.bot.question(event, question)
            event.edit_original_response.assert_awaited_once_with(content="해당없음")
            message = direct_message(question)
            await self.bot.on_message(message)
            message.channel.send.assert_awaited_once_with("해당없음")

    def test_instance_guard(self) -> None:
        """같은 봇은 중복 실행되지 않고 종료 후 다시 실행할 수 있다."""
        with bot_instance("unit-test.preview"):
            with self.assertRaises(RuntimeError), bot_instance("unit-test.normal"):
                self.fail("중복 실행")
            with bot_instance("other-test.normal"):
                pass
        with bot_instance("unit-test.normal"):
            pass

    async def test_isolation_expiry_and_reset(self) -> None:
        """다른 사람, 다른 서버, 초기화 이전 결과는 재사용할 수 없다."""
        view = (await self.submit()).followup.send.return_value.edit.await_args.kwargs["view"]
        for event in (interaction(user=12), interaction(guild=98)):
            await view.menu.callback(event)
            self.assertTrue(event.response.send_message.await_args.kwargs["ephemeral"])
        other = self.bot.sessions.touch((99, 12))
        await self.bot.reset(interaction())
        self.assertIsNone(self.bot.sessions.find((99, 11)))
        self.assertIs(self.bot.sessions.find((99, 12)), other)
        await self.submit()
        stale = interaction()
        await view.menu.callback(stale)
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
        cards = render_recommendation(result, demo=False)
        self.assertEqual(len(cards), 3)
        self.assertLessEqual(sum(len(item) for item in cards), 6000)
        self.assertTrue(all(len(item.value) <= 1024 for item in cards[1].fields))
