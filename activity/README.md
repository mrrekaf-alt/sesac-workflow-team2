# Discord Activity 실행

채널의 `청년 지원 챗봇 열기` 버튼은 본인만 볼 수 있는 조건 입력창을 엽니다. 나이, 거주 지역, 취업 상태, 관심 분야를 입력하면 실제 정책 그래프로 추천하고, 서버의 본인 전용 응답과 DM에서 후속 질문을 이어갑니다.

다른 계정의 실제 시험에서 Discord는 Activity 실행을 지역 제한 오류 `403 / 20060`으로 거절한 뒤 해당 클릭 요청까지 폐기했습니다. 이어서 모달을 보내도 `404 / 10062`가 발생하므로, 공개용 버튼은 처음부터 비공개 조건 입력으로 응답합니다. 이 변경은 Activity 지역 제한 자체를 해제하는 기능이 아닙니다. Discord의 지역별 이용 가능 여부는 [공식 앱 이용 안내](https://support-apps.discord.com/hc/en-us/articles/26593412574359-How-to-Use-Apps)를 참고합니다.

Activity용 웹 화면과 API는 유지합니다. Discord에서 Activity 실행이 허용된 계정은 앱 실행기로 해당 화면을 열 수 있으며, `activity_server.py`가 OAuth 코드를 교환하고 로그인 사용자를 확인한 뒤 동일한 정책 그래프에 요청합니다. 앱 전체 공개 인증과 별개로, 지역 제한이 있는 계정의 Activity 실행은 보장하지 않습니다.

조건·질문 입력창을 제출하면 검색을 시작하기 전에 접수 메시지를 보내 입력창을 닫고, 같은 비공개 메시지를 최종 결과로 갱신합니다. 검색이 오래 걸려도 재제출할 필요가 없습니다.

성공한 추천과 답변 아래에는 실제 정책에 값이 있는 항목으로 만든 후속 질문을 최대 3개 표시합니다. `1번`, `2번`, `3번` 버튼이나 채팅의 번호 입력으로 선택할 수 있고, 각 질문은 해당 정책 ID와 연결됩니다. 새 질문을 보내면 이전 선택지는 비활성화됩니다. 같은 질문 목록과 번호 선택은 기존 Discord DM 및 서버 비공개 응답에서도 제공됩니다.

## Discord Developer Portal 설정

기존 봇과 같은 Discord Application에서 진행합니다.

1. **Activities** 설정에서 Activities를 켭니다.
2. 개발 중 Activity URL Mapping을 추가합니다. URL Mapping의 prefix는 `/`이고 target은 이 Activity 서버를 가리키는 개발용 HTTPS 주소입니다. 로컬 테스트는 HTTPS 터널 주소를 사용합니다.
3. **OAuth2 > General**의 Application ID와 Client Secret을 로컬 `.env`에 아래 이름으로 설정합니다. Client Secret은 브라우저 코드나 저장소에 넣지 않습니다.
4. 앱이 대상 테스트 서버에 설치되어 있고 봇이 실행 명령에 필요한 서버 및 채널 권한을 갖는지 확인합니다.

## 로컬 개발

```powershell
cd activity
npm ci
npm run dev -- --host 127.0.0.1
```

화면만 미리 볼 때는 `http://127.0.0.1:5173/?preview=1`을 엽니다. 이 모드는 로그인이나 API 호출 없이 가상 정책 응답을 표시합니다. 실제 Activity 연결에 필요한 빌드는 아래처럼 만듭니다.

```powershell
npm run build
cd ..
```

저장소 루트 `.env`에 다음 값을 설정합니다.

```dotenv
DISCORD_BOT_TOKEN=발급받은_봇_토큰
DISCORD_GUILD_ID=테스트_서버_ID
ACTIVITY_CLIENT_ID=Discord_Application_ID
ACTIVITY_CLIENT_SECRET=Discord_OAuth2_Client_Secret
ACTIVITY_HOST=0.0.0.0
ACTIVITY_PORT=8765
```

Activity 서버와 실제 정책 그래프를 함께 시작하고, 지정한 안내 채널에 챗봇 시작 버튼을 게시합니다.

```powershell
uv run python bot.py --backend graph --activity --launcher-channel 채널_ID --post-launcher
```

Discord Developer Portal의 URL Mapping이 가리키는 주소에서 8765 포트의 Activity 서버를 HTTPS로 접근할 수 있어야 합니다. 서버가 시작된 뒤 채널 버튼을 누르면 비공개 조건 입력창이 열립니다. Activity 화면은 실행이 허용된 계정의 Discord 앱 실행기에서 확인합니다. 중단은 `Ctrl+C`입니다.

`--backend graph` 대신 `--backend mock`을 쓰면 임시 정책으로 화면 흐름을 확인합니다. 실제 공개 서버에서 쓰려면 URL Mapping이 계속 접근 가능한 HTTPS 호스트를 가리키도록 별도 배포가 필요합니다.

## Railway 배포

Docker 빌드는 Activity 화면을 먼저 만들고 실제 그래프·프롬프트·봇 코드를 함께 포함합니다. 기본 실행은 `railway_start.py`이며 시연 데이터로 대체하지 않습니다. Railway의 `PORT` 환경변수를 우선 사용하고 `/healthz`는 Discord Gateway 연결까지 완료된 경우에만 200을 반환합니다.

서비스의 빌더는 Dockerfile, 복제본은 1개로 설정합니다. HTTP 상태 점검 경로는 `/healthz`, 제한 시간은 180초, 실패 재시작은 최대 5회로 설정합니다. 이 값은 Railway 서비스 설정에 저장하며, 폐기 예정인 `railway.toml` 형식에 의존하지 않습니다.

Railway 서비스에는 `DISCORD_BOT_TOKEN`, `DISCORD_GUILD_ID`, `DISCORD_LAUNCHER_CHANNEL_ID`, `ACTIVITY_CLIENT_ID`, `ACTIVITY_CLIENT_SECRET`, `SUPABASE_DB_URL`, `UPSTAGE_API_KEY`를 설정합니다. 토큰과 비밀키는 서비스 환경변수에만 저장하고 빌드 파일이나 Git에 포함하지 않습니다. 공개 도메인을 생성한 뒤 Developer Portal의 Activity URL Mapping을 해당 도메인으로 바꿉니다.

`POLICY_REFRESH_ENABLED=1`이면 서버 시작 시 당일 누락된 갱신을 보충하고, 이후 매일 한국 시간 03시에 API 재수집부터 벡터 DB 갱신까지 실행합니다. 갱신 실패는 봇을 종료하지 않고 30분 후 재시도합니다. 이 기능에는 기존 수집 API의 인증 환경변수도 필요합니다. DB의 일일 성공 검사와 임대가 로컬 예약 작업과의 중복 갱신을 방지합니다.

같은 Discord 봇을 PC와 Railway에서 동시에 실행하면 버튼 요청을 중복 처리할 수 있으므로 배포 전환 시 PC의 봇 프로세스를 종료합니다. 무료 제공 범위·계정 인증·네트워크 제한은 Railway 계정의 실제 상태를 확인해야 합니다.
