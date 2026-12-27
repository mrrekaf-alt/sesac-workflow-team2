"""Discord와 정책 검색 그래프가 주고받는 값. 사용자 ID는 봇 내부에만 둔다."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

OUT_OF_SCOPE = "해당없음"

Employment = Literal["미취업", "재직", "자영업", "기타", "미입력"]
Interest = Literal["지원금", "취업", "주거", "복지", "전체"]
Action = Literal["recommend", "question", "detail"]


class UserProfile(BaseModel):
    """추천에 필요한 최소 조건만 저장한다."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", frozen=True)
    age: int = Field(ge=0, strict=True)
    region: str = Field(max_length=32)
    employment: Employment
    interest: Interest

    @field_validator("region")
    @classmethod
    def validate_region(cls, value: str) -> str:
        """동명이역 구분에 필요한 시·도와 시·군·구까지만 받는다."""
        name = " ".join(value.split())
        if name in {"세종", "세종시", "세종특별자치시"}:
            return "세종특별자치시"
        if not re.fullmatch(r"[가-힣]{2,10} [가-힣]{1,9}[시군구](?: [가-힣]{1,9}구)?", name):
            raise ValueError("예시처럼 시·도와 시·군·구까지만 입력해 주세요. 예) 서울 마포구")
        return name


class BotRequest(BaseModel):
    """실제 그래프와 시연용 백엔드가 공유하는 요청이다."""

    action: Action
    question: str = Field(min_length=1, max_length=500)
    user_profile: UserProfile | None = None
    policy_id: str | None = None
    source: str | None = None


class Policy(BaseModel):
    """추천 카드와 상세 화면에서 함께 쓰는 정책 정보다."""

    policy_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=120)
    source: str = Field(default="", max_length=80)
    collected_at: str = Field(default="", max_length=40)
    reason: str = ""
    additional_check: str = ""
    benefit: str = ""
    eligibility: str = ""
    documents: str = ""
    application: str = ""
    deadline: str = ""
    source_url: HttpUrl | None = None


class FollowupQuestion(BaseModel):
    """답할 근거가 있는 정책과 연결한 후속 질문이다."""

    question: str = Field(min_length=1, max_length=500)
    policy_id: str = Field(min_length=1, max_length=100)
    source: str = Field(default="", max_length=80)


class BotResponse(BaseModel):
    """정책 추천과 근거 부족, 입력 보완, 장애를 구분한다."""

    status: Literal["success", "need_input", "empty", "out_of_scope", "error"]
    answer: str = Field(min_length=1)
    policies: list[Policy] = Field(default_factory=list, max_length=3)
    visited_nodes: list[str] = Field(default_factory=list)
    used_tools: list[str] = Field(default_factory=list)
    followups: list[FollowupQuestion] = Field(default_factory=list, max_length=3)
