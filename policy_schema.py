"""네 공공 API에서 정규화한 정책 레코드와 근거의 공통 형식이다."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PolicySource = Literal["youth_policy", "gov24_benefit", "bokji_local", "bokji_central"]


class DeadlineEvidence(BaseModel):
    """마감 시각을 뒷받침하는 원문과 공식 링크다."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    deadline_at: datetime
    quote: str
    url: str
    page: int | None = None
    section: int | None = None
    parent_url: str | None = None


class EvidenceParagraph(BaseModel):
    """검색과 답변 근거에 사용할 출처별 원문 문단이다."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    section: str
    text: str
    url: str


class LookupAttempt(BaseModel):
    """마감 근거를 찾으려고 확인한 페이지와 결과다."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    status: str


class PolicyRecord(BaseModel):
    """출처별 정책 한 건을 공통 필드와 원본 응답으로 보존한다."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    source_api: PolicySource
    source_id: str
    duplicate_group_id: str | None = None
    title: str
    provider_name: str | None = None
    region: str | None = None
    district: str | None = None
    region_code: str | None = None
    target_age_min: int | None = Field(default=None, ge=0)
    target_age_max: int | None = Field(default=None, ge=0)
    employment_condition: str | None = None
    income_condition: str | None = None
    housing_condition: str | None = None
    target_condition: str | None = None
    selection_criteria: str | None = None
    condition_codes_json: str | None = None
    description: str | None = None
    support_content: str | None = None
    application_period_raw: str | None = None
    application_start: date | None = None
    application_end: date | None = None
    application_method: str | None = None
    required_documents: str | None = None
    application_url: str | None = None
    source_url: str
    last_updated: str | None = None
    collected_at: datetime
    raw_payload: str
    deadline_at: datetime | None = None
    evidence: list[DeadlineEvidence] = Field(default_factory=list)
    paragraphs: list[EvidenceParagraph] = Field(default_factory=list)
    lookup: list[LookupAttempt] = Field(default_factory=list)
