"""LangGraph에서 호출할 저장 공고 조회 도구."""
import re
from datetime import date, datetime, timedelta, timezone

from db import fetch_notices

KST = timezone(timedelta(hours=9))
INTERESTS = {
    "취업": ("취업", "구직", "인턴", "자격시험", "자격취득"),
    "주거": ("주택", "월세", "임차", "주거", "이사비"),
    "창업": ("창업", "청년상인"),
    "건강": ("건강", "검진", "치료"),
    "저축": ("저축", "적금", "청년통장"),
}


def deadline_status(row: dict, now: datetime) -> str:
    """한국 시각으로 접수 상태를 판단하고 날짜만 있는 마감 당일은 구분한다."""
    if now.utcoffset() is None:
        raise ValueError("기준 시각에 시간대가 필요합니다.")
    today = now.astimezone(KST).date()
    if row["application_start"] and today < date.fromisoformat(row["application_start"]):
        return "접수 예정"
    if row["deadline_at"]:
        return "마감" if now >= datetime.fromisoformat(row["deadline_at"]) else (
            "접수 중" if row["application_start"] else "마감 전·개시일 미확인")
    if row["application_end"]:
        end = date.fromisoformat(row["application_end"])
        if today > end:
            return "마감"
        if today == end:
            return "마감일·시각 미확인"
        if row["application_start"]:
            return "접수 중"
    if "상시" in (row["application_period_raw"] or ""):
        return "상시 접수 안내"
    return "접수 상태 미확인"


def check_deadline(notice_id: str) -> dict:
    """공고 ID의 신청 기간, 한국 시각 기준 상태와 원문 근거를 조회한다."""
    rows = fetch_notices(notice_id)
    if not rows:
        return {"id": notice_id, "status": "공고 없음"}
    row = rows[0]
    now = datetime.now(KST)
    return {"id": notice_id, "status": deadline_status(row, now), "checked_at": now.isoformat(),
            **{k: row[k] for k in ("title", "application_period_raw", "application_end", "deadline_at",
                                   "evidence", "source_url", "collected_at")}}


def match_notices(age: int, region: str, interest: str, employment: str = "",
                  education: str = "") -> list[dict]:
    """나이·거주지·관심 분야로 후보 3건까지 찾아 근거와 추가 확인 조건을 반환한다."""
    if type(age) is not int or age < 0 or not region.strip() or not interest.strip():
        raise ValueError("만 나이(0 이상 정수), 거주지, 관심 분야가 필요합니다.")
    terms = re.findall(r"[가-힣A-Za-z0-9]+", interest.lower())
    if not terms:
        raise ValueError("관심 분야를 입력하세요.")
    terms = set(terms).union(*(INTERESTS.get(t, ()) for t in terms))
    residence = region.strip().replace("서울특별시", "서울").replace("서울시", "서울")
    district = re.search(r"[가-힣]+구(?=\s|$)", residence)
    now = datetime.now(KST)
    ranked = []
    for row in fetch_notices():
        status = deadline_status(row, now)
        if status in {"마감", "접수 예정"}:
            continue
        low, high = row["target_age_min"], row["target_age_max"]
        if (low is not None and age < low) or (high is not None and age > high):
            continue
        area = (row["region"] or "").replace("서울특별시", "서울")
        if area and area not in residence and not (area == "서울" and district and residence == district[0]):
            continue
        if row["district"] and district and row["district"] != district[0]:
            continue
        title = row["title"].lower()
        body = " ".join(row[k] or "" for k in ("description", "support_content")).lower()
        matched = sorted(t for t in terms if t in title or t in body)
        if not matched:
            continue
        work = row["employment_condition"] or ""
        if employment in {"재직", "재직자", "취업자"} and "미취업" in work and not any(
                term in work for term in ("단기근로", "단기 근로", "재직자")):
            continue
        # 기관의 소재지나 미해석 지역 코드만으로 신청자의 거주 자격을 확정할 수 없다.
        local_scope_unknown = not area and not row["district"] and (
            bool(row.get("region_code")) or row["source_api"] in {"youth_policy", "bokji_local"}
        )
        reasons = ["관심 분야 일치: " + ", ".join(matched)]
        if low is not None or high is not None:
            reasons.append(f"만 {age}세가 문서에서 추출한 연령 조건에 해당")
        if row["district"] and row["district"] in residence:
            reasons.append("거주 자치구 일치")
        extra = list(dict.fromkeys(row[k] for k in ("target_condition", "selection_criteria",
                              "employment_condition", "income_condition", "housing_condition") if row[k]))
        if local_scope_unknown:
            extra.insert(0, f"거주 요건 확인 필요: {region.strip()} 거주자의 신청 가능 여부를 공식 공고에서 확인하세요.")
        if low is None and high is None:
            extra.append("연령 조건 원문 확인")
        if row["district"] and not district:
            extra.append("자치구 확인: " + row["district"])
        if education:
            extra.append(f"학력({education})의 세부 요건은 원문 확인")
        if status != "접수 중":
            extra.append("예산·현재 접수 여부는 담당 기관 확인")
        score = (not local_scope_unknown, sum(t in title for t in matched), len(matched),
                 status in {"접수 중", "상시 접수 안내"}, len(reasons))
        ranked.append((score, row["duplicate_group_id"] or row["id"], {
            "id": row["id"], "title": row["title"], "source_api": row["source_api"],
            "source_id": row["source_id"], "source_url": row["source_url"], "status": status,
            "reasons": reasons, "needs_check": extra}))
    seen = set()
    results = []
    for _, group, candidate in sorted(ranked, key=lambda item: item[0], reverse=True):
        if group not in seen:
            seen.add(group)
            results.append(candidate)
        if len(results) == 3:
            break
    return results
