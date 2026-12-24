"""온통청년·정부24·복지로에서 정책 상세와 문단별 근거를 출처별 JSON으로 저장한다."""
import argparse
import io
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from heapq import heappop, heappush
from urllib.parse import parse_qs, urljoin, urldefrag
from xml.etree import ElementTree
from zipfile import ZipFile
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from dotenv import load_dotenv
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
API = "https://www.youthcenter.go.kr/go/ythip/getPlcy"
KST = timezone(timedelta(hours=9))
MAX_PAGES = 24
SEOUL_BOARD = "https://youth.seoul.go.kr/bbs/list.do"
FIELDS = {"plcyExplnCn": "사업 설명", "plcySprtCn": "지원 내용", "addAplyQlfcCndCn": "추가 자격",
          "ptcpPrpTrgtCn": "참여 제한", "aplyYmd": "신청 기간", "plcyAplyMthdCn": "신청 방법",
          "sbmsnDcmntCn": "제출 서류", "etcMttrCn": "기타 안내"}


class DirectOnly(HTTPRedirectHandler):
    """인증 정보나 요청이 다른 사이트로 전달되는 것을 막는다."""

    def redirect_request(self, *args: object) -> None:
        """주소 변경 응답을 호출 실패로 처리한다."""
        return None


def read_url(url: str) -> tuple[bytes, str]:
    """지정한 주소의 응답을 크기 제한 안에서 읽는다."""
    with build_opener(DirectOnly()).open(url, timeout=15) as response:
        data = response.read(8_000_001)
        if len(data) > 8_000_000:
            raise ValueError("응답 크기 초과")
        return data, response.headers.get_content_charset() or "utf-8"


def text_lines(html: str) -> list[str]:
    """본문과 이미지 대체 텍스트를 줄 단위로 추출한다."""
    html = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", html, flags=re.I | re.S)
    html = re.sub(r'<img\b[^>]*?\balt="([^"]*)"[^>]*>', r"\n\1\n", html, flags=re.I)
    html = re.sub(r"<(?:br\b[^>]*|/(?:div|p|li|tr|h\d))>", "\n", html, flags=re.I)
    return [" ".join(line.split()) for line in unescape(re.sub("<[^>]+>", "", html)).splitlines() if line.strip()]


def date_pattern(day: date) -> str:
    """공고문에서 사용하는 숫자·한글 날짜 표기를 만든다."""
    return rf"(?<!\d)(?:{day.year}\s*[.년/-]\s*)?0?{day.month}\s*[.월/-]\s*0?{day.day}(?!\d)\s*[.일]?"


def find_deadline(lines: list[str], start: date, end: date, url: str) -> list[dict]:
    """신청 기간의 양 끝 날짜와 종료 시각이 함께 명시된 근거만 추출한다."""
    weekday = r"\s*(?:\([월화수목금토일]\))?\s*"
    clock = r"(오전|오후)?\s*(\d{1,2})(?::(\d{2})|시(?:\s*(\d{1,2})분)?)"
    pattern = re.compile(r"(?:신청|접수|모집)\s*(?:기간|일시)?\s*[:：]?\s*" + date_pattern(start)
                         + weekday + r"(?:\d{1,2}:\d{2})?\s*[~∼～]\s*" + date_pattern(end) + weekday + clock)
    hits = []
    # HTML의 항목명과 날짜가 서로 다른 요소에 들어갈 수 있다.
    combined = [line + " " + lines[index + 1] if index + 1 < len(lines)
                and re.search(r"(?:신청|접수|모집)\s*(?:기간|일시|마감)\s*[:：]?\s*$", line)
                else line for index, line in enumerate(lines)]
    closing = re.compile(r"(?:신청|접수|모집)\s*마감(?:일시|일)?\s*[:：]?\s*" + date_pattern(end) + weekday + clock)
    for line in combined:
        for match in (*pattern.finditer(line), *closing.finditer(line)):
            period, hour, minute, hangul_minute = match.groups()
            hour, minute = int(hour), int(minute or hangul_minute or 0)
            if period and not 1 <= hour <= 12 or minute >= 60 or hour >= 24:
                continue
            if period:
                hour = hour % 12 + (12 if period == "오후" else 0)
            stamp = datetime(end.year, end.month, end.day, hour, minute, tzinfo=KST)
            hits.append({"deadline_at": stamp.isoformat(), "quote": match.group().strip(), "url": url})
    return hits


def official_page(url: str) -> bool:
    """정부 도메인의 표준 HTTPS 주소만 방문한다."""
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(re.fullmatch(r"[a-zA-Z0-9.-]+\.go\.kr", parts.netloc))


class NoticeLinks(HTMLParser):
    """링크의 실제 주소와 화면에 표시된 이름을 함께 읽는다."""

    def __init__(self, base: str) -> None:
        """현재 페이지 기준으로 상대 주소를 해석한다."""
        super().__init__()
        self.base = base
        self.links: list[tuple[str, str]] = []
        self.href = ""
        self.label: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """일반 링크와 서울시 공지 게시판의 상세 링크를 읽는다."""
        attr = dict(attrs)
        if tag == "a":
            self.href = attr.get("href") or ""
            self.label = [attr.get("title") or ""]
            if self.base.startswith(SEOUL_BOARD + "?"):
                match = re.fullmatch(r"goView\('(\d+)'\);?", attr.get("onclick") or "")
                if match:
                    board = parse_qs(urlsplit(self.base).query).get("key", [""])[0]
                    self.href = "/bbs/view.do?" + urlencode({"key": board, "pstSn": match[1]})
            if urlsplit(self.base).hostname == "youth.seoul.go.kr" and urlsplit(self.base).path == "/youthConts.do":
                action = attr.get("onclick") or ""
                query = parse_qs(urlsplit(self.base).query)
                if re.fullmatch(r"goTabKind\('200'\);?", action):
                    query.update(tabKind=["200"])
                    self.href = "/youthConts.do?" + urlencode(query, doseq=True)
                match = re.fullmatch(r"goView\('201','(\d+)'\);?", action)
                if match:
                    query.update(tabKind=["201"], sc_pstSn=[match[1]])
                    self.href = "/youthConts.do?" + urlencode(query, doseq=True)
        elif tag == "img" and self.href:
            self.label.append(attr.get("alt") or "")

    def handle_data(self, data: str) -> None:
        """링크 안의 표시 문구를 모은다."""
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag: str) -> None:
        """첨부파일 다운로드 경로도 일반 링크와 함께 정규화한다."""
        if tag == "a" and self.href:
            url = urldefrag(urljoin(self.base, self.href)).url
            if url != self.base and official_page(url):
                self.links.append((url, " ".join(" ".join(self.label).split())))
            self.href = ""


def attachment_text(data: bytes) -> list[tuple[str, int, str]]:
    """PDF는 쪽별로, HWPX는 본문 섹션별로 텍스트를 읽는다."""
    if data.startswith(b"%PDF-"):
        return [("page", n, page.extract_text() or "") for n, page in enumerate(PdfReader(io.BytesIO(data)).pages, 1)]
    if data.startswith(b"PK"):
        with ZipFile(io.BytesIO(data)) as archive:
            sections = sorted(item.filename for item in archive.infolist()
                              if re.fullmatch(r"Contents/section\d+\.xml", item.filename))
            if sum(archive.getinfo(name).file_size for name in sections) > 20_000_000:
                raise ValueError("HWPX 본문 크기 초과")
            return [("section", n, " ".join(ElementTree.fromstring(archive.read(name)).itertext()))
                    for n, name in enumerate(sections, 1)]
    return []


def discover(row: dict, start: date, end: date, log: list[dict]) -> list[dict]:
    """기관 페이지·게시판에서 해당 사업의 공고와 첨부 근거를 탐색한다."""
    words = [w for w in re.findall(r"[가-힣A-Za-z0-9]+", row["plcyNm"])
             if len(w) >= 2 and not re.fullmatch(r"\d+년?|지원|사업|모집|공고|참여자|청년|서울시?", w)]
    if not words:
        return []
    term = max(words, key=len)
    rounds = re.findall(r"\d+\s*(?:차|회차|분기)|상반기|하반기", row["plcyNm"])
    queue: list[tuple[int, int, str, str, str]] = []
    seen: set[str] = set()
    hits: list[dict] = []

    def enqueue(priority: int, depth: int, url: str, label: str = "", parent: str = "") -> None:
        """탐색 깊이와 공식 도메인을 확인해 방문 후보로 넣는다."""
        if url and official_page(url) and depth <= 3 and url not in seen:
            heappush(queue, (priority, depth, url, label, parent))

    for key in ("aplyUrlAddr", "refUrlAddr1", "refUrlAddr2"):
        url = row.get(key) or ""
        enqueue(4, 0, url)
        if urlsplit(url).hostname == "youth.seoul.go.kr":
            for page in range(1, 4):
                query = urlencode(dict(key="2303300002", sc="pstTtl", sw=term, pageIndex=page))
                enqueue(3 + page, 0, SEOUL_BOARD + "?" + query)

    while queue and len(seen) < MAX_PAGES:
        _, depth, url, label, parent = heappop(queue)
        if url in seen:
            continue
        seen.add(url)
        entry = {"url": url, "status": "근거 미확인"}
        log.append(entry)
        try:
            data, charset = read_url(url)
            if data.startswith((b"%PDF-", b"PK", b"\xd0\xcf")):
                sections = attachment_text(data)
                entry["status"] = "첨부 확인" if sections else "첨부 텍스트 추출 미지원"
                for unit, n, text in sections:
                    if not parent and term not in text:
                        continue
                    for hit in find_deadline([" ".join(text.split())], start, end, url):
                        if str(start.year) in text or (parent and not re.search(r"20\d{2}\s*(?:년|[./-])", text)):
                            hits.append({**hit, unit: n, "parent_url": parent or None})
                continue
            html = data.decode(charset, errors="replace")
            lines = text_lines(html)
            # 목록의 서로 다른 공고 문장이 섞이지 않게 링크 제목 또는 본문 제목을 확인한다.
            headings = re.findall(r"<(?:h[1-6]|title)\b[^>]*>(.*?)</(?:h[1-6]|title)>", html, re.I | re.S)
            identity = " ".join([label, *text_lines(" ".join(headings))])
            matched = (all(w in re.sub(r"\s+", "", identity) for w in words if w != "지원사업")
                       and all(r in identity for r in rounds)
                       and str(start.year) in " ".join([identity, *lines]))
            if matched:
                found = find_deadline(lines, start, end, url)
                hits.extend(found)
                if found:
                    entry["status"] = "본문 시각 확인"
            parser = NoticeLinks(url)
            parser.feed(html)
            for target, caption in parser.links:
                full = target.lower() + " " + caption.lower()
                if re.search(r"\.(?:pdf|hwpx?)(?:\b|$)|filedown|filedownld|파일 다운로드", full):
                    if matched and not re.search("신청서|동의서|작성양식", caption):
                        enqueue(0, depth + 1, target, caption, url)
                elif term in re.sub(r"\s+", "", caption):
                    priority = 1 if str(start.year) in caption and re.search("모집|공고", caption) else 6
                    enqueue(priority, depth + 1, target, caption)
                elif re.search("공지사항|모집공고|사업공고|공고문", caption):
                    enqueue(8, depth + 1, target, caption)
            if hits and not any(item[0] <= 1 and item[2] not in seen for item in queue):
                break
        except Exception as error:
            entry["status"] = type(error).__name__
    return hits


def collect(row: dict) -> dict:
    """정책 하나의 원문과 마감 근거를 정리한다."""
    policy_id = row["plcyNo"]
    detail = "https://www.youthcenter.go.kr/youthPolicy/ythPlcyTotalSearch/ythPlcyDetail/" + policy_id
    paragraphs = [{"section": label, "text": str(row[key]), "url": detail} for key, label in FIELDS.items() if row.get(key)]
    result = {"policy_id": policy_id, "title": row["plcyNm"], "collected_at": datetime.now(KST).isoformat(),
              "source_url": detail, "application_period": row.get("aplyYmd"), "end_date": None,
              "deadline_at": None, "evidence": [], "lookup": [], "paragraphs": paragraphs, "api_record": row}
    dates = re.fullmatch(r"\s*(\d{8})\s*~\s*(\d{8})\s*", row.get("aplyYmd") or "")
    if not dates:
        return result
    start, end = (date.fromisoformat(value) for value in dates.groups())
    result["end_date"] = end.isoformat()
    hits = find_deadline([p["text"] for p in paragraphs], start, end, detail)
    if not hits:
        hits = discover(row, start, end, result["lookup"])
    result["evidence"] = hits
    times = {hit["deadline_at"] for hit in hits}
    if len(times) == 1:
        result["deadline_at"] = times.pop()
    return result


GOV = "https://api.odcloud.kr/api/gov24/v3/"
WELFARE = "https://apis.data.go.kr/B554287/"
SERVICES = {
    "local": ("LocalGovernmentWelfareInformations/LcgvWelfare", ""),
    "central": ("NationalWelfareInformationsV001/NationalWelfare", "V001"),
}


def request_data(endpoint: str, key: str, params: dict) -> bytes:
    """공공데이터포털 인증키를 한 번만 URL 인코딩한다."""
    from urllib.parse import unquote
    return read_url(endpoint + "?" + urlencode({"serviceKey": unquote(key), **params}))[0]


def government_rows(key: str, args: argparse.Namespace) -> list[tuple[dict, dict]]:
    """정부24 목록에서 받은 ID와 일치하는 상세 레코드를 조회한다."""
    params = {"page": args.page, "perPage": args.size, "returnType": "JSON"}
    if args.policy_id:
        params["cond[서비스ID::EQ]"] = args.policy_id
    elif args.keyword:
        params["cond[서비스명::LIKE]"] = args.keyword
    rows = json.loads(request_data(GOV + "serviceList", key, params))["data"]
    result = []
    for row in rows:
        identifier = str(row["서비스ID"])
        if args.policy_id and identifier != args.policy_id:
            continue
        query = {"page": 1, "perPage": 1, "returnType": "JSON", "cond[서비스ID::EQ]": identifier}
        details = json.loads(request_data(GOV + "serviceDetail", key, query))["data"]
        if not details or str(details[0]["서비스ID"]) != identifier:
            raise ValueError("정부24 목록·상세 ID 불일치")
        result.append((row, details[0]))
    return result


def xml_record(node: ElementTree.Element) -> dict:
    """XML 반복 항목을 목록으로 보존한다."""
    record = {}
    for child in node:
        value = xml_record(child) if len(child) else (child.text or "").strip()
        if child.tag.endswith("List"):
            record.setdefault(child.tag, []).append(value)
        else:
            record[child.tag] = value
    return record


def welfare_rows(key: str, args: argparse.Namespace) -> list[tuple[dict, dict]]:
    """복지로 목록을 고정 10건씩 읽고 요청 범위의 상세를 결합한다."""
    path, suffix = SERVICES[args.source]
    def fetch(operation: str, params: dict) -> tuple[ElementTree.Element, bytes]:
        """서비스 결과 코드를 확인한 XML만 반환한다."""
        raw = request_data(WELFARE + path + operation + suffix, key, params)
        root = ElementTree.fromstring(raw)
        if root.findtext("resultCode") not in ("0", "00", "000", "0000"):
            raise ValueError("복지로 응답 오류")
        return root, raw

    offset = (args.page - 1) * args.size
    summaries = []
    if args.policy_id:
        summaries.append({"servId": args.policy_id})
    else:
        for index in range(offset // 10, (offset + args.size - 1) // 10 + 1):
            params = dict(pageNo=index + 1, numOfRows=10, srchKeyCode="003")
            if args.source == "central":
                params["callTp"] = "L"
            else:
                params["ctpvNm"] = "서울특별시"
            if args.keyword:
                params["searchWrd"] = args.keyword
            root, _ = fetch("list", params)
            items = root.findall("servList")
            summaries.extend(xml_record(item) for pos, item in enumerate(items, index * 10)
                             if offset <= pos < offset + args.size)
            if (index + 1) * 10 >= int(root.findtext("totalCount") or 0):
                break
    result = []
    for row in summaries:
        node, raw = fetch("detailed", {"servId": row["servId"], "callTp": "D"})
        detail = xml_record(node)
        detail["_raw_xml"] = raw.decode("utf-8-sig")
        if detail.get("servId") != row["servId"]:
            raise ValueError("복지로 목록·상세 ID 불일치")
        result.append((row, detail))
    return result


def public_record(source: str, summary: dict, detail: dict) -> dict:
    """기관별 상세 자료를 기존 정책 JSON과 같은 필드로 변환한다."""
    row = {**summary, **{k: v for k, v in detail.items() if v}}
    if source == "gov24":
        identifier, title = str(row["서비스ID"]), row["서비스명"]
        url = row["상세조회URL"]
        fields = {name: row.get(key) for name, key in [
            ("사업 설명", "서비스목적"), ("지원 대상", "지원대상"), ("선정 기준", "선정기준"),
            ("지원 내용", "지원내용"), ("신청 기간", "신청기한"), ("신청 방법", "신청방법"),
            ("제출 서류", "구비서류"), ("담당 기관", "소관기관명")]}
        period = row.get("신청기한")
    else:
        identifier, title = row["servId"], row["servNm"]
        category = "02" if source == "local" else "01"
        url = row.get("servDtlLink") or ("https://www.bokjiro.go.kr/ssis-tbu/twataa/wlfareInfo/"
               "moveTWAT52011M.do?" + urlencode({"wlfareInfoId": identifier, "wlfareInfoReldBztpCd": category}))
        steps = [step["servSeDetailLink"] for step in row.get("applmetList", []) if step.get("servSeDetailLink")]
        fields = {"사업 설명": row.get("wlfareInfoOutlCn") or row.get("servDgst"),
                  "지원 대상": row.get("sprtTrgtCn") or row.get("tgtrDtlCn"), "선정 기준": row.get("slctCritCn"),
                  "지원 내용": row.get("alwServCn"), "신청 방법": row.get("aplyMtdCn") or "\n".join(steps),
                  "담당 기관": row.get("bizChrDeptNm") or row.get("jurMnofNm"), "지역": row.get("ctpvNm")}
        # 신청 안내에 명시된 경우에만 상시 접수를 기록한다.
        period = None
        method = fields.get("신청 방법") or ""
        ongoing = re.search(r"상시\s*(?:접수|신청)", method)
        if ongoing:
            period = ongoing.group()
            fields["신청 기간"] = period
    paragraphs = [{"section": name, "text": "\n".join(text_lines(value)), "url": url}
                  for name, value in fields.items() if isinstance(value, str) and value.strip()]
    record = {"policy_id": identifier, "title": title, "collected_at": datetime.now(KST).isoformat(),
              "source_url": url, "application_period": period, "end_date": None, "deadline_at": None,
              "evidence": [], "lookup": [], "paragraphs": paragraphs, "api_record": {"list": summary, "detail": detail}}
    # 두 날짜가 모두 명시된 단일 접수 기간에만 기존 마감 근거 수집을 적용한다.
    token = r"(20\d{2})[./-]?\s*(\d{1,2})[./-]?\s*(\d{1,2})\.?"
    match = re.fullmatch(token + r"\s*~\s*" + token, (period or "").strip())
    if match:
        values = list(map(int, match.groups()))
        start, end = date(*values[:3]), date(*values[3:])
        record["end_date"] = end.isoformat()
        hits = find_deadline([p["text"] for p in paragraphs], start, end, url)
        if not hits:
            hits = discover({"plcyNm": title, "refUrlAddr1": url,
                             "aplyUrlAddr": row.get("온라인신청사이트URL")}, start, end, record["lookup"])
        record["evidence"] = hits
        times = {h["deadline_at"] for h in hits}
        if len(times) == 1:
            record["deadline_at"] = times.pop()
    return record


SOURCE_NAMES = {"youth": "youth_policy", "gov24": "gov24_benefit",
                "local": "bokji_local", "central": "bokji_central"}


def team_record(source: str, record: dict) -> dict:
    """수집 결과를 팀 공통 구조로 변환하고 마감 근거와 검색 문단을 보존한다."""
    payload = record["api_record"]
    row = payload if source == "youth" else {
        **payload["list"], **{k: v for k, v in payload["detail"].items() if v}}
    sections = {p["section"]: p["text"] for p in record["paragraphs"]}
    source_api = SOURCE_NAMES[source]
    source_id = str(record["policy_id"])
    target = sections.get("지원 대상") or row.get("addAplyQlfcCndCn") or None
    selection = sections.get("선정 기준")
    conditions = "\n".join(filter(None, [target, selection]))

    def excerpts(pattern: str) -> str | None:
        """조건 키워드를 포함한 원문 행을 그대로 반환한다."""
        return "\n".join(line for line in conditions.splitlines() if re.search(pattern, line)) or None

    age_min = age_max = None
    if source == "youth" and row.get("sprtTrgtAgeLmtYn") == "Y":
        bounds = [row.get("sprtTrgtMinAge"), row.get("sprtTrgtMaxAge")]
        age_min, age_max = [int(v) if str(v).isdigit() else None for v in bounds]
    elif target:
        # 대상 첫 줄에 하나의 명시적인 범위가 있는 경우만 숫자로 옮긴다.
        age = re.match(r"^[○ㅇ•\s]*(?:연령\s*:\s*)?(?:만\s*)?(\d{1,2})\s*세?\s*(?:이상\s*)?[~∼～]\s*(?:만\s*)?(\d{1,2})\s*세", target)
        if age:
            age_min, age_max = map(int, age.groups())
        else:
            upper = re.match(r"^[○ㅇ•\s]*만\s*(\d{1,2})\s*세\s*이하", target)
            age_max = int(upper[1]) if upper else None

    period = record.get("application_period")
    start_date = None
    end_date = record.get("end_date")
    if end_date and period:
        match = re.match(r"\s*(20\d{2})[./-]?(\d{1,2})[./-]?(\d{1,2})", period)
        if match:
            start_date = date(*map(int, match.groups())).isoformat()
    codes = {k: row[k] for k in ("jobCd", "schoolCd", "earnCndSeCd", "mrgSttsCd", "plcyMajorCd",
             "sbizCd", "sprtTrgtAgeLmtYn", "lifeArray", "trgterIndvdlArray", "intrsThemaArray")
             if row.get(k)}
    region = row.get("ctpvNm") or None
    district = row.get("sggNm") or None
    if source == "gov24" and (area := re.fullmatch(r"(서울특별시)(?: ([가-힣]+구))?", row.get("소관기관명", ""))):
        region, district = area.groups()
    region_code = row.get("zipCd") or None
    if region_code and all(re.fullmatch(r"11\d{3}", c.strip()) for c in region_code.split(",") if c.strip()):
        region = "서울특별시"
    application_url = row.get("aplyUrlAddr") or row.get("온라인신청사이트URL")
    return {
        "id": f"{source_api}:{source_id}", "source_api": source_api, "source_id": source_id,
        "duplicate_group_id": None, "title": record["title"],
        "provider_name": row.get("sprvsnInstCdNm") or sections.get("담당 기관"),
        "region": region, "district": district, "region_code": region_code,
        "target_age_min": age_min, "target_age_max": age_max,
        "employment_condition": excerpts("취업|재직|근로|사업자등록|구직"),
        "income_condition": row.get("earnEtcCn") or excerpts("소득|건강보험료"),
        "housing_condition": excerpts("무주택|임차|월세|전세|거주 형태"),
        "target_condition": target, "selection_criteria": selection,
        "condition_codes_json": json.dumps(codes, ensure_ascii=False) if codes else None,
        "description": sections.get("사업 설명") or row.get("서비스목적요약") or None,
        "support_content": sections.get("지원 내용"), "application_period_raw": period,
        "application_start": start_date, "application_end": end_date,
        "application_method": sections.get("신청 방법"), "required_documents": sections.get("제출 서류"),
        "application_url": application_url or None, "source_url": record["source_url"],
        "last_updated": row.get("lastMdfcnDt") or row.get("수정일시") or row.get("lastModYmd") or None,
        "collected_at": record["collected_at"],
        "raw_payload": row.get("_raw_xml") or json.dumps(payload, ensure_ascii=False),
        "deadline_at": record["deadline_at"], "evidence": record["evidence"],
        "paragraphs": record["paragraphs"], "lookup": record["lookup"],
    }


def save_record(source: str, record: dict) -> None:
    """출처별 폴더에서 같은 서비스 ID의 문서를 원자적으로 교체한다."""
    record = team_record(source, record)
    identifier = record["source_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier):
        raise ValueError("잘못된 서비스 ID")
    folder = ROOT / "data/docs" / source
    folder.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=folder, delete=False, encoding="utf-8") as file:
        json.dump(record, file, ensure_ascii=False, indent=2)
    Path(file.name).replace(folder / f"{identifier}.json")
    print(identifier, record["title"], record["deadline_at"] or "마감 시각 미확인")


def main() -> None:
    """지정한 정책 또는 검색 결과 한 페이지를 저장한다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["youth", "gov24", "local", "central"], default="youth")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--policy-id")
    group.add_argument("--keyword")
    parser.add_argument("--page", type=int, default=1)
    parser.add_argument("--size", type=int, default=5)
    args = parser.parse_args()
    if args.page < 1 or not 1 <= args.size <= 100:
        parser.error("페이지는 1 이상, 건수는 1~100으로 입력하세요.")
    if (ROOT / ".env").is_file():
        load_dotenv(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    if args.source != "youth":
        key = os.getenv("DATA_GO_KR_API_KEY")
        if not key:
            sys.exit("DATA_GO_KR_API_KEY 설정을 확인하세요.")
        try:
            rows = (government_rows if args.source == "gov24" else welfare_rows)(key, args)
            for summary, detail in rows:
                save_record(args.source, public_record(args.source, summary, detail))
        except (OSError, KeyError, ValueError, ElementTree.ParseError) as error:
            sys.exit(f"{args.source} 수집 실패 ({type(error).__name__})")
        print(f"{len(rows)}건 수집")
        return
    key = os.getenv("YOUTH_POLICY_API_KEY")
    if not key:
        sys.exit("YOUTH_POLICY_API_KEY 설정을 확인하세요.")
    params = dict(apiKeyNm=key, pageNum=args.page, pageSize=args.size, rtnType="json")
    if args.policy_id:
        params["plcyNo"] = args.policy_id
    if args.keyword:
        params["plcyNm"] = args.keyword
    try:
        raw, _ = read_url(API + "?" + urlencode(params))
        payload = json.loads(raw)
        if str(payload.get("resultCode")) != "200":
            sys.exit("온통청년 응답 오류. 키와 검색 조건을 확인하세요.")
        rows = payload["result"]["youthPolicyList"]
    except HTTPError as error:
        sys.exit(f"온통청년 HTTP 오류 {error.code}")
    except (OSError, ValueError, KeyError):
        sys.exit("온통청년 연결 또는 응답 형식 오류")
    for row in rows:
        policy_id = row["plcyNo"]
        if not re.fullmatch(r"\d+", policy_id) or args.policy_id and args.policy_id != policy_id:
            raise ValueError("응답 정책 ID 불일치")
        save_record("youth", collect(row))
    print(f"{len(rows)}건 수집")


if __name__ == "__main__":
    main()
