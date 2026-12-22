"""PR 을 열거나 PR 브랜치에 push 할 때마다 바뀐 .py 파일과 prompts 폴더의 .md 파일을 GPT-6 Luna(Timely Router)에 보내 리뷰를 받고, 댓글 본문을 review.md 에 씁니다.

GitHub Actions 의 "GPT-6 Luna에 리뷰 요청" 단계가 실행합니다. 파이썬 기본 모듈만 씁니다.
어떤 경우에도 성공으로 끝나고(빨간 X 없음), 무슨 일이 있었는지는 댓글 본문에 한글로 적습니다.
비교 기준은 환경 변수 BASE_SHA(PR 의 base 브랜치 commit)이고, git diff BASE_SHA...HEAD 로 이 PR 에서 바뀐 것만 봅니다.
댓글 맨 위 줄은 "리뷰 결과: 지적 N개", "리뷰 결과: 지적 없음", "리뷰하지 못함: (까닭)" 가운데 하나입니다.
"""
import json
import os
import re
import subprocess
import urllib.error
import urllib.request

URL = "https://api.timelyrouter.ai/v1/chat/completions"  # Timely Router(6일차 Jev 를 부른 곳, 키도 같음)
MODEL = "gpt-6-luna"
KEY_NAME = "TIMELY_API_KEY"  # GitHub Secrets 에 둘 키 이름
MAX_CHARS = 60000  # 모델에 보내는 바뀐 내용의 최대 글자 수(강사 예시의 리뷰용 PR 이 약 31,000자)
MAX_DESIGN_CHARS = 4000  # 함께 보내는 design.md 의 최대 글자 수
UNFILLED_DESIGN = "(누가 쓰는가)"  # 스타터 design.md 1번 기획의 대상 사용자 칸 안내 문장. 그대로 남아 있으면 아직 채우지 않은 양식입니다
TIMEOUT = 180  # 모델의 답을 기다리는 최대 초
OUTPUT = "review.md"

TITLE = "## AI 코드 리뷰\n\n"
NOTICE = "AI가 쓴 리뷰라 틀릴 수 있습니다. 지적을 반영하기 전에 코드와 실행 결과로 직접 확인합니다.\n\n"
NEXT_PUSH = " PR 브랜치에 push 하면 다시 리뷰합니다. 같은 commit 으로 다시 리뷰하려면 Actions 탭의 이 실행에서 Re-run all jobs 를 누릅니다."

NO_KEY = (
    "GitHub Secrets 에 TIMELY_API_KEY 가 없어 리뷰하지 않았습니다.\n\n"
    "1. 저장소를 만든 팀원이 저장소의 **Settings** 에서 **Secrets and variables**, **Actions** 를 차례로 엽니다\n"
    "2. **New repository secret** 을 누르고 **Name** 에 TIMELY_API_KEY, **Secret** 에 Timely Router 키(6일차에 받은 Jev 키)를 넣은 뒤 **Add secret** 을 누릅니다\n"
    "3. PR 브랜치에 push 하거나 Actions 탭의 이 실행에서 Re-run all jobs 를 누르면 리뷰 댓글이 달립니다\n"
)
NO_CHANGE = "이 PR 에는 바뀐 .py 파일과 prompts 폴더의 .md 파일이 없어 리뷰하지 않았습니다.\n"
FAILED = {
    401: "Timely Router 가 키를 받지 않았습니다(401). GitHub Secrets 의 TIMELY_API_KEY 값이 맞는지 확인합니다.",
    402: "Timely Router 의 남은 지급량이 없어 호출하지 못했습니다(402). 강사에게 알립니다.",
    403: "이 키로는 GPT-6 Luna 를 호출할 수 없습니다(403). Timely Router 에서 남은 지급량을 확인합니다.",
    429: "요청이 많아 Timely Router 가 잠시 받지 않았습니다(429).",
}
TIMED_OUT = f"GPT-6 Luna 가 {TIMEOUT}초 안에 답하지 않았습니다."
NO_CONNECTION = "Timely Router 에 연결하지 못했습니다."
BROKEN = "리뷰를 만드는 중에 문제가 생겼습니다. 계속되면 강사에게 알립니다."
CUT = f"바뀐 내용이 길어 앞부분만 봤습니다(앞 {MAX_CHARS:,}자).\n\n"
CUT_NOTE = "\n(바뀐 내용이 길어 여기서 잘랐다. 잘린 뒤의 줄은 지적하지 않는다)"
LEAK = (
    "> **주의: 키 유출**\n"
    "> 지금 저장소의 파일에 API 키로 보이는 값이 있습니다(파일: {files}). "
    "공개 저장소에 올라간 키는 파일을 지워도 commit 기록에 남으므로 아래 순서대로 바로 합니다.\n"
    "> 1. push 를 멈춥니다\n"
    "> 2. 키를 발급한 곳(Upstage Console 이나 Timely Router)에서 그 키를 폐기합니다\n"
    "> 3. 새 키를 발급합니다\n"
    "> 4. 노출된 키를 넣어 둔 곳만 새 키로 바꿉니다(내 .env 와 팀 저장소 Secrets)\n"
    "> 5. 파일에 적힌 키를 지우고 commit, push 합니다\n"
    "> 6. 강사에게 알립니다\n"
    ">\n"
    "> 키를 파일에서 지운 commit 을 push 하면 이 주의는 더 붙지 않습니다.\n\n"
)

# 키로 보이는 값의 모양. 마지막 괄호 안이 가릴 부분입니다
SECRET_PATTERNS = [
    r"\b(up_[A-Za-z0-9]{16,})",  # Upstage 키 모양(up_ 로 시작한다고 추정)
    r"\b(tk_[A-Za-z0-9_\-]{20,})",  # Timely Router 키 모양(tk_ 로 시작)
    r"\b(sk-[A-Za-z0-9_\-]{20,})",  # 다른 AI 서비스 키 모양
    r"\b(gh[pousr]_[A-Za-z0-9]{20,})",  # GitHub 토큰 모양
    r"Bearer\s+([A-Za-z0-9_\-.]{20,})",
    # 2일차 .env 꼴(UPSTAGE_API_KEY=값)과 코드 꼴(UPSTAGE_API_KEY = "값", setdefault("UPSTAGE_API_KEY", "값")). TIMELY_API_KEY 도 같습니다
    r"(?:UPSTAGE|TIMELY)_API_KEY[\"'\]]*\s*[=:,]\s*[\"']?((?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{16,})",
    # 이름이 키처럼 보이는 변수에 넣은 값(숫자가 섞인 16자 이상)
    r"(?i)(?:api_?key|secret|token|password)[\"'\]]*\s*[=:]\s*[\"']?((?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{16,})",
    # 따옴표 안의 긴 값(글자와 숫자가 섞인 32자 이상)
    r"[\"']((?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,})[\"']",
]

PROMPT = """너는 LangChain 과 LangGraph 로 문서 기반 워크플로를 만드는 학생 팀의 PR 을 리뷰한다. 학생들은 프로그래밍을 처음 배우는 비전공자다.
학생이 읽는 글이므로 쉬운 말과 합쇼체(~합니다)로 쓴다.

[받는 것]
- 이 PR 에서 바뀐 .py 파일과 prompts 폴더 .md 파일의 차이(diff). 바뀌지 않은 줄도 앞뒤로 함께 와서 작은 파일은 전체가 보인다. 줄 앞의 숫자는 바뀐 뒤 파일의 줄 번호이고, +는 더한 줄, -는 지운 줄이다
- design.md(있을 때). 팀이 정한 기획, 문서, 질문 유형, 도구, 문서 밖 질문 안내, 시스템 구조도, 그래프 설계, 역할이다
- design.md 의 칸이 비어 있거나 괄호 안 안내 글만 있으면 아직 채우지 않은 것이다. 그 칸과는 코드를 견주지 않는다
- 코드는 팀이 직접 만든 것이다. 이 PR 에서 바뀌지 않은 파일은 오지 않는다
- 팀은 AGENTS.md 의 규칙을 따른다: 프롬프트는 prompts 폴더의 .md 파일에 두고, 근거 표시는 [쪽 N], [문단 N], [도구]이며, 근거가 없으면 지어내지 않고 문서에서 찾지 못했다고 알리며 확인할 곳을 안내한다. 파일 이름과 그래프 구조는 팀이 design.md 에 정한다
- 키는 내 컴퓨터에서는 .env, 배포한 앱(Streamlit)에서는 Secrets 가 넣어 준 환경 변수로 읽는다. .env 가 있을 때만 .env 를 읽는 코드(load_env() 나 python-dotenv)와 os.getenv, st.secrets 로 읽는 코드는 맞다
- 코드에 적힌 키 값은 [가림] 으로 바뀌어 온다. os.getenv 로 키를 읽는 코드와 .env 에 키를 적으라고 안내하는 문장은 키가 드러난 것이 아니다

[쓰는 것]
1. 잘된 점 한 줄
2. 지적 3개까지. + 로 표시된 줄(이번에 더하거나 바꾼 줄)에서 실제로 잘못 동작하는 곳만 고른다. 나머지 줄은 문맥으로만 읽는다. 고칠 것이 없으면 "지적 없음"이 좋은 리뷰이므로 개수를 채우려고 찾지 않는다. 중요한 것부터 고른다: (1) API 키나 DB 접속 주소가 코드나 프롬프트에 드러나는 문제 (2) .py 안에 프롬프트 글을 적은 문제 (3) 근거 표시 없이 답하는 길이 생겨 근거 없는 답이 찾지 못함 안내로 바뀌지 않는 문제 (4) 분류에 쓰는 질문 유형 이름과 라우팅에 쓰는 유형 이름의 글자가 다르거나 design.md 의 유형, 도구와 어긋나는 곳
3. 지적마다 자리(파일 이름과 문제가 있는 줄의 번호. 여러 줄이면 첫 줄), 이유(문제가 되는 코드를 짧게 인용하고 왜 잘못 동작하는지 한두 문장), Codex에 보낼 요청(그대로 붙여 넣을 한 문장)
4. 지적이 하나도 없으면 지적 대신 **지적 없음** 한 줄만 쓴다. 지적이 있으면 이 줄을 쓰지 않는다

[하지 말 것]
- 받은 diff 에 없는 줄이나 파일을 말하지 않는다
- API 키나 비밀 값을 인용하지 않는다
- 새 기능을 제안하지 않는다
- 아직 만들지 않은 것(design.md 에는 있지만 코드에 없는 것)은 지적하지 않는다
- "~할 수 있습니다" 같은 추측만으로 지적하지 않는다
- 코드가 이미 하고 있는 일을 하지 않는다고 지적하지 않는다. 지적하기 전에 그 줄의 앞뒤 코드를 다시 읽는다
- 코드 전체를 다시 써 주지 않는다

[형식]
**잘된 점**: (한 줄)

**지적 1**
- 자리: doc_search.py 12줄
- 이유: (한두 문장)
- Codex에 보낼 요청: (한 문장)
"""


def git(*args):
    # git 명령을 실행하고 (끝난 상태, 출력 글자)를 돌려줍니다
    done = subprocess.run(["git", "-c", "core.quotePath=false", *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout


def reviewed(name):
    # 리뷰할 파일인지 봅니다: .py 파일과 prompts 폴더의 .md 파일(.github 폴더는 뺍니다)
    if name.startswith(".github/"):
        return False
    return name.endswith(".py") or (name.startswith("prompts/") and name.endswith(".md"))


def changed_diff(base):
    # 이 PR 에서 바뀐 리뷰 대상 파일 이름과 그 차이를 돌려줍니다(지운 파일은 뺍니다. -U300 은 바뀐 곳 앞뒤 300줄을 함께 담아 작은 파일은 전체가 갑니다)
    _, names = git("diff", "--name-only", "-z", "--diff-filter=d", f"{base}...HEAD")
    files = [name for name in names.split("\0") if name and reviewed(name)]
    if not files:
        return [], ""
    _, diff = git("--literal-pathspecs", "diff", "--no-color", "-U300", f"{base}...HEAD", "--", *files)
    return files, diff


def leaked_files():
    # 지금 저장소의 파일(이 스크립트가 있는 .github/scripts 는 뺍니다)에서 키로 보이는 값이 든 파일 이름을 돌려줍니다
    _, names = git("ls-files", "-z")
    found = []
    for name in names.split("\0"):
        if not name or name.startswith(".github/scripts/") or not os.path.isfile(name):
            continue
        with open(name, encoding="utf-8", errors="replace") as f:
            text = f.read(1000000)
        if "\0" not in text and mask_secrets(text)[1]:
            found.append(name)
    return found


def number_lines(diff):
    # diff 의 더한 줄과 그대로인 줄 앞에 바뀐 뒤 파일의 줄 번호를 붙입니다
    out, line_no, in_hunk = [], 0, False
    for line in diff.splitlines():
        hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
        if line.startswith("diff --git"):
            in_hunk = False
        if hunk:
            in_hunk, line_no = True, int(hunk.group(1))
            out.append(line)
        elif in_hunk and line[:1] in ("+", " "):
            out.append(f"{line_no:>4} {line}")
            line_no += 1
        else:
            out.append(f"     {line}")
    return "\n".join(out)


def mask_secrets(text):
    # 키로 보이는 값을 [가림] 으로 바꾸고, 바꾼 개수를 함께 돌려줍니다
    count = 0
    for pattern in SECRET_PATTERNS:
        text, n = re.subn(pattern, lambda m: m.group(0).replace(m.group(1), "[가림]"), text)
        count += n
    return text, count


def read_design():
    # design.md 가 있고 채워져 있으면 앞부분을 읽어 돌려줍니다(채우지 않은 양식은 보내지 않습니다)
    if not os.path.exists("design.md"):
        return ""
    with open("design.md", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if UNFILLED_DESIGN in text:  # 양식의 안내 문장이 그대로면 설계와 견줄 내용이 없습니다
        return ""
    return text[:MAX_DESIGN_CHARS]


def ask_model(key, user_text):
    # 모델에 리뷰를 요청하고 답 글자를 돌려줍니다
    body = {"model": MODEL, "messages": [{"role": "system", "content": PROMPT},
                                         {"role": "user", "content": user_text}]}
    request = urllib.request.Request(
        URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                 "User-Agent": "sesac-ai-review"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        result = json.loads(response.read().decode("utf-8"))
    answer = result["choices"][0]["message"]["content"].strip()
    if "**지적 1**" in answer:  # 지적이 있는데 "지적 없음" 줄까지 쓴 답이면 그 줄을 뺍니다
        answer = "\n".join(line for line in answer.splitlines() if not line.startswith("**지적 없음**")).strip()
    return answer


def first_line(answer):
    # 댓글 맨 위 줄: 지적 개수를 셉니다
    count = len(re.findall(r"^\*\*지적 \d+\*\*", answer, re.M))
    return f"리뷰 결과: 지적 {count}개\n\n" if count else "리뷰 결과: 지적 없음\n\n"


def not_reviewed(reason):
    # 리뷰하지 못했을 때의 맨 위 줄입니다
    return f"리뷰하지 못함: {reason}\n\n"


def review():
    # 경우마다 댓글 본문을 만듭니다. 모델에 보내는 글에서는 키로 보이는 값을 모두 가립니다
    base = os.getenv("BASE_SHA", "").strip() or "HEAD~1"
    files, diff = changed_diff(base)
    leaked = leaked_files()
    head = TITLE
    leak = LEAK.format(files=", ".join(leaked)) if leaked else ""
    key = os.getenv(KEY_NAME, "").strip()
    if not key:
        return head + not_reviewed("키 없음") + leak + NO_KEY
    if not files:
        return head + not_reviewed("바뀐 .py 파일과 prompts 폴더의 .md 파일 없음") + leak + NO_CHANGE
    diff, _ = mask_secrets(number_lines(diff))
    design, _ = mask_secrets(read_design())
    cut = ""
    if len(diff) > MAX_CHARS:
        cut = CUT
        diff = diff[:MAX_CHARS].rsplit("\n", 1)[0] + CUT_NOTE  # 줄 중간에서 자르지 않습니다
    user_text = "바뀐 내용(diff):\n" + diff
    if design:
        user_text = "design.md:\n" + design + "\n\n" + user_text
    footer = f"\n\n---\n리뷰한 파일: {', '.join(files)} (모델 {MODEL})\n"
    try:
        answer = ask_model(key, user_text)
    except urllib.error.HTTPError as error:
        failed = FAILED.get(error.code, f"GPT-6 Luna 를 호출하지 못했습니다(상태 코드 {error.code}).")
        return head + not_reviewed(str(error.code)) + leak + failed + NEXT_PUSH + footer
    except TimeoutError:
        return head + not_reviewed("시간 초과") + leak + TIMED_OUT + NEXT_PUSH + footer
    except urllib.error.URLError as error:
        timed_out = isinstance(error.reason, TimeoutError)
        return head + not_reviewed("시간 초과" if timed_out else "연결 실패") + leak + (TIMED_OUT if timed_out else NO_CONNECTION) + NEXT_PUSH + footer
    except Exception:  # 깨진 응답이어도 키 유출 주의는 남깁니다
        return head + not_reviewed("응답 오류") + leak + BROKEN + NEXT_PUSH + footer
    if not answer:
        return head + not_reviewed("빈 응답") + leak + BROKEN + NEXT_PUSH + footer
    return head + first_line(answer) + leak + NOTICE + cut + answer + footer


def main():
    try:
        body = review()
    except Exception:  # 무슨 일이 있어도 댓글로 알리고 성공으로 끝냅니다
        body = TITLE + not_reviewed("스크립트 오류") + BROKEN + NEXT_PUSH + "\n"
    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(body)
    print("댓글 본문을 review.md 에 썼습니다.")


if __name__ == "__main__":
    main()
