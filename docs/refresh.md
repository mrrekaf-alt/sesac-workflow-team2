# 정책·벡터 DB 자동 갱신

`refresh.py`는 현재 `youth_support.notices`에 등록된 정책 ID를 온통청년, 정부24, 복지로 지자체·중앙부처 API에서 다시 조회합니다. 정상 응답의 출처·ID·필수 문단을 검사하고, 변경된 문단만 Upstage 임베딩으로 변환합니다. 마지막에 정책, 벡터, 마지막 성공 시각을 같은 DB 트랜잭션에서 확정합니다. 실행 중인 봇은 재시작 없이 다음 DB 조회부터 갱신된 내용을 사용합니다.

## 수집 범위와 실패 처리

- 현재 등록된 정책의 최신 상세를 다시 수집합니다. 새 정책 검색이나 경기·제주 등 수집 지역 확장은 이 작업에 포함되지 않습니다.
- 기존 수집기의 ID 상세 조회와 정규화 함수를 사용합니다. 복지로 상세에 빠진 목록의 지역 정보는 등록 정책에서 보존합니다.
- API 조회는 정책별 최대 세 번 재시도합니다. 한 정책이라도 끝내 실패하면 정책·벡터 DB 전체를 기존 상태로 유지합니다. 조회되지 않는 정책을 임의로 삭제하지 않습니다.
- 임베딩에 실패해도 DB를 바꾸지 않습니다. 벡터 적재 실패 시 정책 적재도 롤백합니다. 성공한 재색인에서는 내용이 줄어 사라진 문단도 정리합니다.
- 임베딩이 같은 문단은 재사용하고 수집일·출처 메타데이터만 갱신합니다. 새로운 내용이나 변경된 내용에만 임베딩 사용량이 발생합니다.
- DB의 30분 임대와 갱신 시 소유권 검사로 여러 프로세스·PC의 중복 실행을 막습니다. 수집 중에는 임대를 연장합니다. 같은 한국 날짜에 성공한 작업은 기본 실행에서 건너뜁니다.

## 환경 설정

서버 환경변수 또는 기존 루트 `.env` 설정을 사용합니다. 키나 접속 주소를 명령행 인자로 넘기지 않습니다.

| 환경변수 | 용도 |
| --- | --- |
| `YOUTH_POLICY_API_KEY` | 온통청년 |
| `DATA_GO_KR_API_KEY` | 기존 정부24·복지로 공공데이터포털 공용 키 |
| `GOV24_API_KEY`, `BOKJI_LOCAL_API_KEY`, `BOKJI_CENTRAL_API_KEY` | 별도 키를 쓰는 경우 공용 키보다 우선 |
| `SUPABASE_DB_URL` | 정책·벡터 DB |
| `UPSTAGE_API_KEY` | 임베딩 |

## Windows 예약 등록

저장소 루트에서 실행합니다.

```powershell
uv sync
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_policy_refresh.ps1
```

`SeSAC-YouthPolicy-DailyRefresh` 작업이 매일 **03:00 한국 시간**과 현재 사용자의 로그인 시 실행됩니다. 당일 이미 성공했으면 로그인 실행은 조회 후 종료합니다. 예약 시각을 바꾸려면 등록 명령에 `-TimeKst '06:00'`처럼 지정합니다.

현재 사용자의 로그인 권한으로 실행하며 비밀번호를 저장하지 않습니다. PC가 꺼져 있거나 로그아웃되어 있으면 실행할 수 없습니다. 놓친 작업은 다음 로그인·실행 가능 시점에 보충합니다. 실패한 예약 작업은 30분 간격으로 최대 세 번 다시 실행합니다. 작업은 숨김 창으로 실행하고 기존 Discord 봇 프로세스를 재시작하지 않습니다.

PC를 꺼도 매일 갱신하려면 이 명령을 실행할 상시 서버와 예약 실행 환경이 필요합니다. 이 구현에서 외부 서버 배포는 수행하지 않습니다. 서버의 cron 등에서는 하루 한 번 `uv run --frozen python refresh.py`를 실행하면 됩니다.

## 수동 실행과 점검

```powershell
uv run python refresh.py
uv run python refresh.py --force
uv run python refresh.py --status
Get-ScheduledTaskInfo -TaskName SeSAC-YouthPolicy-DailyRefresh
```

기본 실행은 오늘 성공한 작업을 건너뛰고, `--force`는 당일 성공 여부와 관계없이 다시 시도합니다. 실행 중인 작업을 강제로 중복 실행하지는 않습니다. `--status`는 API 호출 없이 마지막 상태를 조회합니다. 성공·건너뜀은 종료 코드 0, 실패는 1입니다.

로그는 `outputs/refresh.log`, 최신 결과는 `outputs/refresh-latest.json`, 공유 실행 상태는 `youth_support.refresh_state`에 저장됩니다. `last_success_at`은 API 조회부터 벡터 적재까지 모두 성공한 시각입니다. 각 정책·문단의 `collected_at`은 API 원문을 수집한 시각입니다. 로그에는 키, 접속 주소, 인증 URL, 원본 예외 메시지를 기록하지 않습니다.
