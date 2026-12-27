"""Discord Activity 정적 화면과 정책 그래프 API를 제공한다."""

import asyncio
import os
import secrets
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from bot import Backend, YouthBot, get_answer
from schema import BotRequest

ACTIVITY_DIR = Path(__file__).resolve().parent / "activity" / "dist"
DISCORD_API = "https://discord.com/api/v10"


def create_activity_app(backend: Backend, client_id: str, client_secret: str,
                        bot: YouthBot | None = None) -> web.Application:
    """OAuth 코드 교환, 사용자 확인, 기존 그래프 호출 경로를 구성한다."""
    app = web.Application(client_max_size=16 * 1024)
    app["backend"] = backend
    app["client_id"] = client_id
    app["client_secret"] = client_secret
    app["http"] = None

    async def startup(application: web.Application) -> None:
        """Discord API 호출에 재사용할 HTTP 세션을 연다."""
        application["http"] = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))

    async def cleanup(application: web.Application) -> None:
        """HTTP 세션을 닫는다."""
        await application["http"].close()

    async def index(_: web.Request) -> web.Response:
        """빌드된 Activity 화면에 공개 Application ID만 주입한다."""
        path = ACTIVITY_DIR / "index.html"
        if not path.is_file():
            raise web.HTTPServiceUnavailable(text="Activity 화면을 먼저 빌드해 주세요.")
        html = path.read_text(encoding="utf-8").replace("__ACTIVITY_CLIENT_ID__", client_id)
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def health(_: web.Request) -> web.Response:
        """Discord 연결 여부만 공개해 인증 정보 없이 배포 상태를 점검한다."""
        ready = bot is not None and bot.is_ready()
        return web.json_response({"status": "ok" if ready else "starting",
                                  "discord_connected": ready,
                                  "backend": "mock" if bot is not None and bot.demo else "graph"},
                                 status=200 if ready else 503,
                                 headers={"Cache-Control": "no-store"})

    async def assets(request: web.Request) -> web.Response:
        """빌드된 정적 파일만 제공한다."""
        name = request.match_info["name"]
        path = (ACTIVITY_DIR / "assets" / name).resolve()
        if path.parent != (ACTIVITY_DIR / "assets").resolve() or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=3600"})

    async def bot_icon(_: web.Request) -> web.Response:
        """첨부한 청년봇 그림을 Activity 화면에 제공한다."""
        path = ACTIVITY_DIR / "youthbot.png"
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=3600"})

    async def token(request: web.Request) -> web.Response:
        """Activity SDK의 일회용 OAuth 코드를 서버 비밀키로 교환한다."""
        try:
            body = await request.json()
        except (ValueError, web.HTTPBadRequest):
            raise web.HTTPBadRequest(text="OAuth 코드를 확인해 주세요.")
        code = body.get("code") if isinstance(body, dict) else None
        if not isinstance(code, str) or not code or len(code) > 2048:
            raise web.HTTPBadRequest(text="OAuth 코드를 확인해 주세요.")
        http: aiohttp.ClientSession = request.app["http"]
        try:
            async with http.post(
                f"{DISCORD_API}/oauth2/token",
                data={
                    "client_id": request.app["client_id"],
                    "client_secret": request.app["client_secret"],
                    "grant_type": "authorization_code",
                    "code": code,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ) as response:
                result = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise web.HTTPBadGateway(text="Discord 로그인 확인에 실패했어요.")
        access_token = result.get("access_token") if response.status == 200 else None
        if not isinstance(access_token, str):
            raise web.HTTPUnauthorized(text="Discord 로그인을 완료하지 못했어요.")
        return web.json_response({"access_token": access_token}, headers={"Cache-Control": "no-store"})

    async def chat(request: web.Request) -> web.Response:
        """Discord에서 인증한 요청을 검증하고 정책 그래프에 전달한다."""
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or len(auth) > 8192:
            raise web.HTTPUnauthorized(text="Discord 인증이 필요해요.")
        access_token = auth[7:].strip()
        http: aiohttp.ClientSession = request.app["http"]
        try:
            async with http.get(
                f"{DISCORD_API}/oauth2/@me", headers={"Authorization": f"Bearer {access_token}"}
            ) as identity:
                if identity.status != 200:
                    raise web.HTTPUnauthorized(text="Discord 인증이 만료됐어요.")
                account = await identity.json()
                if account.get("application", {}).get("id") != request.app["client_id"]:
                    raise web.HTTPUnauthorized(text="청년봇에서 다시 로그인해 주세요.")
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise web.HTTPBadGateway(text="Discord 인증을 확인할 수 없어요.")
        try:
            payload: Any = await request.json()
            parsed = BotRequest.model_validate(payload)
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text="질문과 입력 조건을 확인해 주세요.")
        response = await get_answer(request.app["backend"], parsed)
        return web.json_response(response.model_dump(mode="json"))

    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    app.router.add_get("/", index)
    app.router.add_get("/healthz", health)
    app.router.add_get("/youthbot.png", bot_icon)
    app.router.add_get("/assets/{name}", assets)
    app.router.add_post("/api/token", token)
    app.router.add_post("/api/chat", chat)
    return app


async def wait_for_activity_secret() -> str:
    """로컬 전용 일회성 폼에서 OAuth 비밀키를 받아 메모리에만 보관한다."""
    ticket = secrets.token_urlsafe(32)
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    local = web.Application(client_max_size=4096)

    async def form(request: web.Request) -> web.Response:
        """사용자에게 비밀키를 디스크에 저장하지 않는 입력 화면을 보여 준다."""
        if request.match_info["ticket"] != ticket:
            raise web.HTTPNotFound()
        html = '''<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>청년봇 Activity 연결</title><style>body{font:16px system-ui;background:#10151c;color:#eef4f7;max-width:560px;margin:12vh auto;padding:24px}input,button{font:inherit;padding:14px;border-radius:10px;border:1px solid #465362;box-sizing:border-box;width:100%;margin:12px 0}button{background:#b5f4d2;font-weight:bold}p{line-height:1.8;color:#b8c7d1}</style>
<h1>청년봇 Activity 연결</h1><p>Discord Developer Portal의 OAuth2 Client Secret을 입력해 주세요. 키는 이 PC의 실행 중인 프로세스 메모리에만 보관하고, 파일이나 로그에 저장하지 않습니다.</p>
<form method="post"><label for="secret">OAuth2 Client Secret</label><input id="secret" name="secret" type="password" autocomplete="off" required minlength="16" maxlength="256"><button type="submit">이 PC의 챗봇에 연결</button></form></html>'''
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"})

    async def submit(request: web.Request) -> web.Response:
        """로컬 폼의 제출만 수락하고 완료 뒤 입력 서버를 종료한다."""
        if request.match_info["ticket"] != ticket or request.headers.get("Origin") != "http://127.0.0.1:8766":
            raise web.HTTPForbidden()
        body = await request.post()
        value = str(body.get("secret", "")).strip()
        if not 16 <= len(value) <= 256 or future.done():
            raise web.HTTPBadRequest()
        asyncio.get_running_loop().call_later(0.5, future.set_result, value)
        return web.Response(text="연결 정보를 받았습니다. Discord에서 챗봇을 여는 중입니다.", content_type="text/html", headers={"Cache-Control": "no-store"})

    local.router.add_get("/{ticket}", form)
    local.router.add_post("/{ticket}", submit)
    runner = web.AppRunner(local, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8766).start()
    print(f"Activity 로컬 비밀키 입력 http://127.0.0.1:8766/{ticket}", flush=True)
    try:
        return await future
    finally:
        await runner.cleanup()


async def run_activity_bot(bot: YouthBot, token: str, backend: Backend, *, setup: bool = False) -> None:
    """Discord 봇과 Activity API를 같은 프로세스에서 실행한다."""
    client_id = os.environ["ACTIVITY_CLIENT_ID"].strip()
    client_secret = os.getenv("ACTIVITY_CLIENT_SECRET", "").strip()
    if not client_secret and setup:
        client_secret = await wait_for_activity_secret()
    if not client_secret:
        raise RuntimeError("Activity OAuth 비밀키를 입력해 주세요.")
    host = os.getenv("ACTIVITY_HOST", "127.0.0.1").strip()
    port = int(os.getenv("PORT") or os.getenv("ACTIVITY_PORT", "8765"))
    runner = web.AppRunner(create_activity_app(backend, client_id, client_secret, bot))
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    print(f"Discord Activity API listening on {host}:{port}", flush=True)
    try:
        await bot.start(token)
    finally:
        await bot.close()
        await runner.cleanup()
