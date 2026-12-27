**발표 자료:** [웹에서 발표 자료 보기](https://sesac-workflow-team2-presentation.vercel.app/) · [PPTX 원본](<presentation/청년 맞춤 지원정보 Discord 봇.pptx>)

# 청년봇 · 청년 맞춤 지원정보 Discord 챗봇

<img src="activity/public/youthbot.png" width="112" alt="청년봇 아이콘">

만 나이·거주 지역·취업 상태·관심 분야를 입력하면 관련 청년정책과 복지서비스를 최대 3건 추천하고, 신청 방법과 구비서류를 공식 자료의 근거와 함께 안내합니다. Discord 안에서 열리는 **Activity 화면**, 기존 봇 명령과 DM을 지원합니다.

추천할 때는 **조건과 맞는 이유, 추가 확인할 요건, 신청 기간과 공식 출처**를 함께 보여 줍니다. 최종 신청 자격이나 선정·당첨 여부는 담당 기관에서 확인해야 합니다.

## 바로 체험하기

1. [Discord 서버에 참여](https://discord.gg/3qcSFAXYw)합니다. 기존 멤버는 다음 단계로 이동합니다.
2. [챗봇 시작 메시지](https://discord.com/channels/1584474997341167666/1584475150475075584/1585299193831100547)에서 **🤖 청년 지원 챗봇 열기**를 누릅니다.
3. 처음 표시되는 Discord 권한 요청을 승인하고 조건을 입력합니다.
4. 추천된 정책·공식 출처를 확인하고, 후속 질문 버튼이나 **1·2·3번 입력**으로 질문을 이어갑니다.

예시 조건은 `만 30세 / 서울 동작구 / 미취업 / 지원금`입니다. 체험 후에는 시작하기 쉬웠는지, 답변이 도움이 됐는지, 우선 개선할 점 한 가지를 운영자에게 알려 주세요. 초대 링크의 확인된 만료 시각은 **2027년 1월 22일 14:14 KST**입니다.

실제 대화는 Discord Activity에서 진행합니다. [Railway 상태 점검](https://youth-discord-bot-production.up.railway.app/healthz)은 HTTP 서버·Discord 연결·백엔드 모드를 확인하는 주소입니다. 정책 DB와 모델의 응답까지 확인하려면 실제 추천과 후속 질문을 실행해야 합니다.

## 주요 기능

| 기능 | 동작 |
| --- | --- |
| 맞춤 정책 추천 | 연령·지역·취업 조건과 관심 분야를 비교해 정책 후보를 최대 3건 제시 |
| 정책 상세 질문 | 선택한 정책의 지원 대상, 선정 기준, 신청 방법, 구비서류, 신청 기간 검색 |
| 근거 표시 | 원문 문단은 `[문단 N]`, 조건 비교·기한 확인 결과는 `[도구]`로 표시하고 공식 링크 제공 |
| 추천 후속 질문 | 실제 자료에 답할 항목이 있는 질문을 최대 3개 제시하고 정책 ID와 연결 |
| 범위 밖 질문 처리 | 개인별 선정·당첨 결과, 조건과 명백히 충돌하는 질문에는 `해당없음`으로 안내 |
| 실행 과정 표시 | 답변 아래에 실제로 지난 그래프 노드와 호출한 도구 표시 |
| 정책 자료 갱신 | 등록 정책의 API 재조회, 정책 DB 적재, 변경 문단의 벡터 갱신을 함께 수행 |

## 데이터와 수집 범위

정책 데이터는 다음 네 API를 사용합니다. 출처와 원본 ID를 묶어 정책을 식별하고, 목록·상세 정보를 공통 스키마로 정규화해 저장합니다.

| 출처 | 수집 항목 | 저장소 폴더 | JSON 건수 |
| --- | --- | --- | ---: |
| [온통청년 청년정책](https://www.data.go.kr/data/15143273/openapi.do) | 연령·지역·취업 조건, 지원 내용, 신청 기간, 공식 링크 | `data/docs/youth/` | 841 |
| [정부24 공공서비스 혜택](https://www.data.go.kr/data/15113968/openapi.do) | 지원 대상, 선정 기준, 구비서류, 신청 방법 | `data/docs/gov24/` | 191 |
| [복지로 지자체 복지서비스](https://www.data.go.kr/data/15108347/openapi.do) | 시·군·구, 지원 대상, 선정 기준, 지원 내용 | `data/docs/local/` | 108 |
| [복지로 중앙부처 복지서비스](https://www.data.go.kr/data/15090532/openapi.do) | 지원 내용, 선정 기준, 신청 절차 | `data/docs/central/` | 161 |
| **합계** | | | **1,301** |

건수는 **2026년 12월 24일 `main`의 로컬 JSON 검증 기준**입니다. 저장소의 파일 수와 운영 DB에 적재·색인된 정책 수는 다를 수 있습니다. 새 JSON을 추가한 뒤에는 DB 적재와 벡터 색인을 별도로 실행합니다.

질문을 받을 때는 **수집해 둔 정책 DB와 벡터 DB를 검색**합니다. 기관 API는 자료를 수집·갱신할 때 호출합니다. 지역별 추천 범위는 적재된 자료에 따라 달라지며, 현재 복지로 지자체 목록 수집기는 서울특별시를 조회하도록 구현되어 있습니다.

## 기술 구성과 처리 흐름

| 구분 | 사용 기술 |
| --- | --- |
| 실행 환경 | Python 3.12, uv, Node.js 22 |
| Discord 연동 | discord.py, Discord Embedded App SDK, OAuth2 |
| 화면·HTTP API | JavaScript·Vite, aiohttp |
| 에이전트 흐름 | LangGraph `StateGraph` |
| 모델·임베딩 | Upstage `ChatUpstage`(`solar-mini-4-5`), `UpstageEmbeddings`(`solar-embedding-1-large`) |
| 데이터·검색 | Supabase PostgreSQL, pgvector, `PGVectorStore` |
| 배포 | Docker, Railway |

```mermaid
flowchart LR
    API["공공 API 4종"] --> ING["수집·검증·정규화"]
    ING --> DB[("Supabase 정책 DB")]
    DB --> EMB["정책 문단 임베딩"]
    EMB --> VDB[("pgvector 문단 색인")]
    USER["Discord 사용자"] <--> UI["Activity·봇 명령·DM"]
    UI <--> SERVER["인증·입력·세션"]
    SERVER <--> GRAPH["LangGraph"]
    GRAPH <--> TOOL["조건 비교·기한 확인"]
    TOOL --> DB
    GRAPH <--> SEARCH["근거 문단 검색"]
    SEARCH --> VDB
    GRAPH <--> MODEL["Upstage 모델"]
```

현재 구현의 기본 노드 순서는 **질문 분류 → 입력 보완 → 조건 비교 → 근거 검색 → 근거 검증 → 답변·안내**입니다. 추천은 조건 비교 도구로 후보를 고르고, 상세 질문은 선택한 정책이나 질문에 지정한 정책으로 검색 범위를 좁힙니다. `StateGraph`의 조건 엣지가 입력 부족·범위 밖·검색 실패·근거 부족 상태에 따라 종료 여부를 결정합니다.

명백한 문서 밖 질문은 입력 보완 단계에서 검색 도구 호출 없이 끝납니다. 검색한 정책·문단이 없거나 답변 근거가 부족하면 해당 상태로 안내하며, 다른 정책의 내용을 대신 붙이지 않습니다. 정책 원문의 제출 서류 값이 `해당없음`인 경우에는 문단 근거를 붙인 정상 답변으로 구분합니다.

## 로컬 실행

아래 명령은 저장소 루트에서 실행하며, Windows PowerShell 기준입니다. Python 3.12와 uv를 준비하고, Activity를 빌드할 때는 Node.js 22와 npm도 준비합니다.

### 1. 저장소와 의존성 준비

```powershell
git clone https://github.com/mrrekaf-alt/sesac-workflow-team2.git
cd sesac-workflow-team2
uv sync --frozen
```

### 2. 환경변수 설정

운영자가 저장소 루트의 `.env` 또는 서버 환경변수에 값을 설정합니다. 아래에는 변수 이름과 용도만 적었습니다. 실제 키·토큰·DB 접속 주소는 Git에 올리지 않습니다.

| 변수 이름 | 사용 단계·용도 |
| --- | --- |
| `DISCORD_BOT_TOKEN` | Discord 봇 인증 |
| `DISCORD_GUILD_ID` | 명령·시작 버튼을 사용할 서버 ID |
| `SUPABASE_DB_URL` | 실제 정책·벡터 DB 접속 |
| `UPSTAGE_API_KEY` | 질문 분류·답변 처리·임베딩 |
| `ACTIVITY_CLIENT_ID` | Activity 실행 시 Discord Application ID(Client ID) |
| `ACTIVITY_CLIENT_SECRET` | Activity의 서버 측 OAuth 코드 교환 |
| `ACTIVITY_HOST`, `ACTIVITY_PORT` | Activity 서버 수신 주소·포트. 로컬 기본값은 `127.0.0.1`, `8765` |
| `DISCORD_LAUNCHER_CHANNEL_ID` | Railway 실행기가 시작 버튼을 게시할 채널 ID |
| `YOUTH_POLICY_API_KEY` | 온통청년 자료 수집·갱신 |
| `DATA_GO_KR_API_KEY` | 정부24·복지로 초기 수집과 갱신의 공공데이터포털 공용 키 |
| `GOV24_API_KEY`, `BOKJI_LOCAL_API_KEY`, `BOKJI_CENTRAL_API_KEY` | `refresh.py`에서 출처별로 공용 키보다 우선 적용하는 선택 변수 |
| `POLICY_REFRESH_ENABLED` | Railway 실행기에서 `1`로 설정하면 일일 갱신 활성화 |

Discord 응답만 실행하려면 봇·DB·Upstage 설정이 필요합니다. 이미 적재된 정책을 검색할 때는 수집 API 키를 다시 사용하지 않으며, 자료 수집·갱신을 실행할 때 해당 출처의 키가 필요합니다.

### 3. 정책 DB 적재와 벡터 색인

먼저 로컬 자료를 검증합니다. 이 명령은 DB에 쓰지 않습니다.

```powershell
uv run --frozen python db.py
```

초기 DB를 구성하거나 수집 자료를 반영할 때, pgvector를 사용할 수 있는 PostgreSQL과 필요한 스키마·테이블 권한을 준비하고 아래 순서로 실행합니다. 두 명령은 각각 **정책 DB에 쓰기**, **임베딩 API 호출 및 벡터 DB 갱신**을 수행합니다.

```powershell
uv run --frozen python db.py --apply
uv run --frozen python rag.py --index
```

주요 테이블은 `youth_support.notices`와 `youth_support.policy_paragraphs`입니다. 정상적으로 구성된 팀 DB를 그대로 사용하는 경우에는 매번 재적재·재색인할 필요가 없습니다.

### 4. 실제 정책 그래프로 Discord 봇 실행

```powershell
uv run --frozen python bot.py --backend graph
```

`logging in using static token`, `connected to Gateway` 로그가 나오면 Discord 연결이 완료된 것입니다. 서버에서 `/시작`, `/정보입력`, `/추천`, `/질문`, `/초기화`를 사용할 수 있습니다. 정책 응답은 DB·모델 연결까지 별도로 준비되어 있어야 합니다.

`--backend`를 생략하면 기본 백엔드는 `mock`입니다. 실제 데이터 확인에는 위와 같이 **`--backend graph`를 지정**합니다. 토큰 없이 카드 형식을 확인할 때는 `uv run --frozen python bot.py --demo`를 사용합니다.

### 5. Discord Activity 실행

Activity 화면을 먼저 빌드합니다.

```powershell
cd activity
npm ci
npm run build
cd ..
```

Developer Portal에서 Activities를 켜고, URL Mapping의 `/`를 이 서버에 접근할 수 있는 **HTTPS 도메인**에 연결합니다. 로컬 테스트에서는 8765 포트로 연결되는 HTTPS 터널을 준비합니다. `.env`에 서버·Application ID·Client Secret을 설정한 뒤 시작 버튼을 게시할 채널 ID를 지정합니다.

```powershell
uv run --frozen python bot.py --backend graph --activity --launcher-channel <채널_ID> --post-launcher
```

`<채널_ID>`는 실제 채널의 숫자 ID로 바꿉니다. 실행 후 Discord 채널의 버튼을 눌러 챗봇을 엽니다. 화면 개발만 할 때는 `activity` 폴더에서 `npm run dev -- --host 127.0.0.1`을 실행하고 `http://127.0.0.1:5173/?preview=1`로 가상 자료를 이용한 미리보기를 볼 수 있습니다.

Activity·OAuth·Railway 설정의 자세한 절차는 [Activity 실행 안내](activity/README.md)를 참고하세요.

## 자료 수집과 매일 갱신

새 자료를 추가할 때는 출처별로 검색한 한 페이지를 JSON으로 수집합니다. `--policy-id`로 특정 자료를 지정할 수도 있으며, `--page`는 1 이상, `--size`는 1~100입니다.

```powershell
uv run --frozen python ingest.py --source youth --keyword 청년 --size 5
uv run --frozen python ingest.py --source gov24 --keyword 청년 --size 5
uv run --frozen python ingest.py --source local --keyword 청년 --size 5
uv run --frozen python ingest.py --source central --keyword 청년 --size 5
```

수집한 뒤에는 `db.py` 검증 → `db.py --apply` 적재 → `rag.py --index` 색인 순서로 반영합니다.

이미 DB에 등록된 정책을 최신화할 때는 아래 명령을 사용합니다.

```powershell
uv run --frozen python refresh.py
uv run --frozen python refresh.py --status
```

- 기본 실행은 같은 한국 날짜에 이미 성공한 갱신을 건너뜁니다. 다시 갱신하려면 `--force`를 지정합니다.
- 정책 DB·벡터 DB·성공 시각을 같은 트랜잭션에서 확정합니다. 수집·임베딩·적재가 실패하면 기존 자료를 유지합니다.
- 자동 갱신 대상은 **등록된 정책 ID**입니다. 신규 정책 발굴과 수집 지역 확대는 별도 작업입니다.
- Railway에서는 `POLICY_REFRESH_ENABLED=1`일 때 시작 시 누락된 갱신을 보충하고, 이후 매일 **03:00 KST**에 실행합니다. 실패하면 30분 뒤 재시도합니다.
- 로컬 Windows 예약 작업은 아래 명령으로 등록합니다. 해당 PC가 실행 가능한 상태여야 동작합니다.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_policy_refresh.ps1
```

갱신 결과는 `youth_support.refresh_state`, `outputs/refresh.log`, `outputs/refresh-latest.json`에서 확인합니다. 동시 실행 제어와 예약 조건은 [갱신 운영 안내](docs/refresh.md)에 정리했습니다.

## Docker·Railway 배포

Dockerfile은 Node 단계에서 Activity를 빌드하고 Python 실행 이미지에 실제 그래프·프롬프트·봇을 포함합니다. 진입점 `railway_start.py`는 실제 정책 그래프로 실행하며, 플랫폼이 지정한 `PORT`를 사용합니다.

```powershell
docker build -t youth-support-bot .
docker run --rm --env-file .env -p 8765:8765 youth-support-bot
```

이 실행기에는 봇·서버·채널 ID, Activity 인증, DB·Upstage 환경변수가 필요합니다. 이미지에는 로컬 JSON 자료가 포함되지 않으므로 DB 적재·색인을 먼저 마쳐야 합니다. Railway에서는 Dockerfile 빌더, 복제본 1개, `/healthz` 상태 점검과 서비스 환경변수를 설정합니다. 같은 봇을 PC와 Railway에서 동시에 실행하면 요청을 중복 처리할 수 있으므로 실행 인스턴스를 하나로 관리합니다.

소스 브랜치와 운영 배포 버전은 별도로 관리합니다. 소스를 pull하거나 새 브랜치를 push한 것만으로 운영 서버가 갱신되었다고 판단하지 말고, 배포 상태와 실제 Discord 응답을 함께 확인합니다.

## 개인정보와 세션

Activity의 조건·질문은 서버와 Upstage API에서 처리합니다. 앱의 그래프 요청에는 Discord 사용자 ID나 접근 토큰을 포함하지 않습니다. 사용자 조건·대화 이력을 정책 DB·벡터 DB에 적재하는 기능은 없습니다.

Activity의 대화와 조건은 실행 중인 화면 메모리에 보관합니다. 기존 봇 명령·DM의 사용자별 서버 메모리 세션은 30분 비활동 후 만료되고, 다음 접근 또는 정리 작업에서 제거됩니다. `/초기화`는 봇 세션을 지우며 Discord에 남은 메시지 기록까지 삭제하지는 않습니다. 상세 주소·주민등록번호·계좌번호 등 개인을 식별하는 정보는 입력하지 마세요.

## 검증과 수정 이력

키·실서비스 연결 없이 실행하는 자동 검증 명령은 다음과 같습니다.

```powershell
uv run --frozen python -B -m unittest discover -s tests -q
```

Activity 변경 시에는 `activity` 폴더에서 `npm run build`도 확인합니다.

[질문 6개 실서비스 검증 기록](check_log.md)에는 **2026년 12월 24일 09:17~09:21 KST**, 코드 `0430b7b`로 실제 Discord Activity에서 확인한 결과가 있습니다. 추천 2건, 신청 방법·구비서류 2건, 문서 밖 질문 2건 모두 예상 노드 경로와 일치했고 DB 원문과 대조했습니다. 구비서류 원문의 `해당없음`과 문서 밖 질문에 대한 `해당없음`은 근거·정책 카드·도구 호출 유무로 구분했습니다. 이 기록은 해당 시점의 결과이며, 이후 변경은 다시 검증해야 합니다.

| 반영 PR | 확인된 변경 |
| --- | --- |
| [#14](https://github.com/mrrekaf-alt/sesac-workflow-team2/pull/14) | 추천 결과의 정책 카드 정보 채움 |
| [#15](https://github.com/mrrekaf-alt/sesac-workflow-team2/pull/15) | Discord Activity, 번호 선택 후속 질문, 짧은 구비서류 근거 처리, 정책·벡터 일일 갱신과 Railway 실행 구성 |
| [#17](https://github.com/mrrekaf-alt/sesac-workflow-team2/pull/17) | 네 API의 수집 자료 1,257건 추가 |

PR 링크는 실제 반영 이력을 가리킵니다. 개별 AI 리뷰 지적의 수용 여부는 각 PR의 리뷰·대화를 기준으로 확인합니다.

## 팀 역할

| GitHub 사용자 이름 | 담당 |
| --- | --- |
| `Minx-0x793` | API 4종 수집·정제, 정책 DB, 조건 비교·기한 도구 |
| `lyw24lyw` | 임베딩, 근거 검색·검증, 답변 처리와 에이전트 그래프 |
| `mrrekaf-alt` | Discord 입력·응답, 세션, 백엔드 연동, Activity와 배포 |

## 저장소 구조

| 파일·폴더 | 역할 |
| --- | --- |
| [design.md](design.md) | 기획·질문 유형·도구·그래프·역할의 초기 설계 |
| [AGENTS.md](AGENTS.md) | 협업·근거 표시·비밀정보 관리 규칙 |
| [bot.py](bot.py), [schema.py](schema.py), [followups.py](followups.py) | Discord 명령·세션, 공통 요청·응답, 후속 질문 |
| [activity_server.py](activity_server.py), [activity/](activity/) | Activity 정적 화면, OAuth 코드 교환, 인증된 채팅 API |
| [graph.py](graph.py), [rag.py](rag.py) | 에이전트 노드·분기와 정책 문단 벡터 검색 |
| [tools.py](tools.py) | 조건 비교와 신청 기간 확인 |
| [ingest.py](ingest.py), [policy_schema.py](policy_schema.py), [db.py](db.py) | API 수집, 정규화 스키마, JSON 검증·DB 적재 |
| [data/docs/](data/docs/) | 출처별 수집 JSON |
| [prompts/](prompts/), [prompts.py](prompts.py) | 분류·답변 프롬프트 파일과 로더 |
| [refresh.py](refresh.py), [scripts/](scripts/), [docs/refresh.md](docs/refresh.md) | 정책·벡터 갱신과 Windows 예약 |
| [Dockerfile](Dockerfile), [railway_start.py](railway_start.py) | Activity 빌드·서버 실행·배포 시 갱신 예약 |
| [tests/](tests/), [check_log.md](check_log.md) | 자동 검증과 실제 질문 실행 기록 |
