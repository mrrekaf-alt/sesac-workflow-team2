"""LangGraph에서 호출할 저장 공고 조회 도구."""
import re
from datetime import date, datetime, timedelta, timezone

from db import fetch_notices

KST = timezone(timedelta(hours=9))
INTERESTS = {
    "취업": ("취업", "구직", "인턴", "자격시험", "자격취득", "응시료", "일자리", "근속"),
    "주거": ("주택", "월세", "임차", "주거", "이사비", "청약", "전세"),
    "복지": ("복지", "수당", "양육", "자립", "건강검진", "생활지원"),
    "창업": ("창업", "청년상인"),
    "건강": ("건강", "검진", "치료"),
    "저축": ("저축", "적금", "청년통장"),
}


# 원본의 시도 코드와 행정 구역 이름을 같은 기준으로 비교한다.
PROVINCES = {
    "11": "서울", "12": "전남광주", "26": "부산", "27": "대구", "28": "인천",
    "29": "광주", "30": "대전", "31": "울산", "36": "세종", "41": "경기",
    "42": "강원", "43": "충북", "44": "충남", "45": "전북", "46": "전남",
    "47": "경북", "48": "경남", "50": "제주", "51": "강원", "52": "전북",
}
ALIASES = {"충청남도": "충남", "충청북도": "충북", "전라남도": "전남", "전라북도": "전북",
           "경상남도": "경남", "경상북도": "경북"}
# 통합 시도 코드만으로는 광산구와 화순군을 구별할 수 없다.
LOCAL_CODES = {"12330": ("광주", "광산구"), "12760": ("전남", "화순군"),
               "44790": ("충남", "청양군"), "44180": ("충남", "보령시")}


def province(name: str) -> str:
    """시도 이름의 정식 명칭과 약칭을 통일한다."""
    return ALIASES.get(name, re.sub(r"(특별자치도|특별자치시|특별시|광역시|시|도)$", "", name))


def region_matches(row: dict, region: str) -> bool:
    """지역 제한이 있는 공고를 전국 공고로 취급하지 않는다."""
    home, *parts = region.split()
    home = province(home)
    area = (row.get("region") or "").split()
    district = row.get("district")
    if district and district not in parts:
        return False
    if area and area[0] not in {"전국", "대한민국"}:
        return province(area[0]) == home and all(p in parts for p in area[1:])
    codes = re.findall(r"\b\d{5}\b", row.get("region_code") or "")
    if codes and "00000" not in codes:
        for code in codes:
            if code in LOCAL_CODES:
                city, county = LOCAL_CODES[code]
                if home in {city, "전남광주"} and county in parts:
                    return True
            elif PROVINCES.get(code[:2]) == home and code.endswith("000"):
                return True
        return False
    provider = (row.get("provider_name") or "").split()
    if provider and province(provider[0]) in PROVINCES.values():
        if province(provider[0]) != home:
            return False
        if len(provider) > 1 and provider[1].endswith(("시", "군", "구")):
            return provider[1] in parts
    return True


def policy_key(row: dict) -> tuple:
    """출처별 표기 차이를 없애되 다른 지역·회차의 사업은 분리한다."""
    if row.get("duplicate_group_id"):
        return ("group", row["duplicate_group_id"])
    title = re.sub(r"\s+|\(보호종료아동\)", "", row["title"])
    title = re.sub(r"(지급|안내)$", "", title)
    title = re.sub(r"^자산형성지원사업\((.+)\)$", r"\1", title)
    provider = (row.get("provider_name") or "").split()
    return (provider[0] if provider else "", row.get("region"), row.get("district"), title)


def age_limits(row: dict) -> tuple[int | None, int | None]:
    """구조화된 연령을 우선하고 누락 시 명시적인 대상 연령 범위를 읽는다."""
    low, high = row.get("target_age_min"), row.get("target_age_max")
    if low == high == 0:
        return None, None
    target = row.get("target_condition") or ""
    bounds = re.search(r"(?:만\s*)?(\d{2})\s*세?\s*(?:이상)?\s*[~∼-]\s*(?:만\s*)?(\d{2})\s*세", target)
    if bounds and not re.search("자녀|아동양육|보호종료", target):
        low = low if low is not None else int(bounds[1])
        high = high if high is not None else int(bounds[2])
    return low, high


def profile_matches(row: dict, age: int, region: str, employment: str, *,
                    allow_uncertain_region: bool = False) -> bool:
    """추천과 직접 조회에서 같은 연령·거주지·취업 조건을 적용한다."""
    low, high = age_limits(row)
    if (low is not None and age < low) or (high is not None and age > high):
        return False
    if not allow_uncertain_region and not region_matches(row, region):
        return False
    work = " ".join(row.get(k) or "" for k in ("employment_condition", "target_condition", "description"))
    if employment in {"재직", "재직자", "취업자", "자영업"}:
        if re.search(r"미취업|구직단념|구직희망|실업자", work) and not re.search(r"재직자도|취업 여부 무관", work):
            return False
    if employment in {"미취업", "자영업"} and re.search(r"정규직으로 취업한|재직자만|재직 중인 근로자", work):
        return False
    return True


def interest_matches(row: dict, interest: str) -> list[str]:
    """분야별 검색어가 정책명이나 설명에 나타나는지 판정한다."""
    if interest == "전체":
        return ["전체"]
    terms = re.findall(r"[가-힣A-Za-z0-9]+", interest.lower())
    terms = set(terms).union(*(INTERESTS.get(t, ()) for t in terms))
    # 부가 혜택에 등장하는 단어만으로 다른 분야의 사업을 추천하지 않는다.
    body = " ".join(row.get(k) or "" for k in ("title", "description")).lower()
    if interest in {"취업", "주거"}:
        if re.search("통장|적금|저축계좌", row["title"]) and "청약" not in row["title"]:
            return []
    else:
        body += " " + (row.get("support_content") or "").lower()
    return sorted(t for t in terms if t in body)


def deadline_status(row: dict, now: datetime) -> str:
    """한국 시각으로 접수 상태를 판단하고 날짜만 있는 마감 당일은 구분한다."""
    if now.utcoffset() is None:
        raise ValueError("기준 시각에 시간대가 필요합니다.")
    today = now.astimezone(KST).date()
    if not row.get("application_end") and not row.get("deadline_at"):
        # 일부 복지로 공고는 신청 일정을 대상 설명에만 명시한다.
        period = " ".join(row.get(k) or "" for k in ("description", "target_condition"))
        dates = re.search(
            r"(?:['’](?P<year>\d{2})년\s*(?:신규(?:수혜자)?\s*)?신청(?:접수)?\s*기간|"
            r"(?P<full>20\d\d)년 모집기간)\s*[:：]\s*[^~\n]{1,32}~\s*"
            r"(?:['’](?P<end_year>\d{2})\.)?(?P<month>\d{1,2})\.(?P<day>\d{1,2})", period)
        if dates:
            year = int(dates["full"] or "20" + dates["year"])
            if dates["end_year"]:
                year = 2000 + int(dates["end_year"])
            try:
                if today > date(year, int(dates["month"]), int(dates["day"])):
                    return "마감"
            except ValueError:
                pass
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
                  education: str = "", *, strict_region: bool = False) -> list[dict]:
    """나이·거주지·관심 분야로 후보 3건까지 찾아 근거와 추가 확인 조건을 반환한다."""
    if type(age) is not int or age < 0 or not region.strip() or not interest.strip():
        raise ValueError("만 나이(0 이상 정수), 거주지, 관심 분야가 필요합니다.")
    now = datetime.now(KST)
    ranked = []
    for row in fetch_notices():
        status = deadline_status(row, now)
        if status in {"마감", "접수 예정"}:
            continue
        # 공용 목록에서는 거주 요건이 불명확한 공고를 뒤로 보내고, Discord는 순위 산정 전에 지역을 검사한다.
        local_scope_unknown = not row.get("region") and not row.get("district") and (
            bool(row.get("region_code")) or row["source_api"] in {"youth_policy", "bokji_local"}
        )
        if not profile_matches(row, age, region, employment,
                               allow_uncertain_region=local_scope_unknown and not strict_region):
            continue
        low, high = age_limits(row)
        title = row["title"].lower()
        matched = interest_matches(row, interest)
        if not matched:
            continue
        reasons = ["관심 분야 일치: " + ", ".join(matched)]
        if low is not None or high is not None:
            reasons.append(f"만 {age}세가 문서에서 추출한 연령 조건에 해당")
        if row["district"]:
            reasons.append("거주 자치구 일치")
        extra = list(dict.fromkeys(row[k] for k in ("target_condition", "selection_criteria",
                              "employment_condition", "income_condition", "housing_condition") if row[k]))
        if local_scope_unknown:
            extra.insert(0, f"거주 요건 확인 필요: {region.strip()} 거주자의 신청 가능 여부를 공식 공고에서 확인하세요.")
        if low is None and high is None:
            extra.append("연령 조건 원문 확인")
        if education:
            extra.append(f"학력({education})의 세부 요건은 원문 확인")
        if status != "접수 중":
            extra.append("예산·현재 접수 여부는 담당 기관 확인")
        score = (not local_scope_unknown, sum(t in title for t in matched), len(matched),
                 status in {"접수 중", "상시 접수 안내"}, len(reasons))
        ranked.append((score, policy_key(row), {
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
