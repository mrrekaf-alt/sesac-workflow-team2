"""프롬프트 문서를 읽어 LangGraph 노드에 전달한다."""

from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"


def load_prompt(name: str, **values: str) -> str:
    """프롬프트 Markdown 파일의 자리표시자를 전달값으로 바꾼다."""
    prompt = (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")
    for key, value in values.items():
        prompt = prompt.replace("{" + key + "}", value)
    return prompt
