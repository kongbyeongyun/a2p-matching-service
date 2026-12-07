"""업체 매칭 데이터 로더 — dashboard/app.py 와 공고매칭.py 가 공유.

vendor_index.json(지역×분야×유형 낙찰이력) + phonebook.json(전화·주소·대표) +
email_book.json(이메일) + price_table.json(세대구간별 시세)을 한 번만 로드하고,
매칭 후보를 뽑는 함수를 제공한다.

세대수는 매칭 필터로 쓰지 않는다 — 실측 확인 결과, 3건 이상 낙찰한 업체·분야
조합 842개 중 64.7%가 세대구간 6개 중 4개 이상에 걸쳐 낙찰받았고 한 구간에만
집중된 경우는 1.8%뿐이었다(가중평균 최다구간 점유율 33%). 즉 업체는 세대 규모로
전문화돼 있지 않으므로 지역×분야×유형까지만 필터링하고, 세대수는 시세 비교용
참고정보로만 둔다.
"""
import json
import datetime
from pathlib import Path
from collections import defaultdict

import os

from config import normalize_company
import unsubscribe as unsub
import marketing_consent as mc
import email_sources as es

# 2026-11-26 결정: 발송용 이메일 = ① 출처가 기록된 이메일(email_sources, 사람이 직접
# 확인해 수집) ② 광고 수신동의 업체의 이메일. 기존 연락처 파일(email_book)은
# 수신동의 업체만 쓰고 나머지는 비운다. EMAIL_SOURCE_ONLY=0이면 예전처럼 전부 쓴다.
SOURCE_ONLY = os.environ.get("EMAIL_SOURCE_ONLY", "1") != "0"
_consent_cache = {"mtime": None, "set": set()}


def _consented():
    try:
        m = mc.LIST_PATH.stat().st_mtime
    except OSError:
        return set()
    if _consent_cache["mtime"] != m:
        _consent_cache["set"] = set(mc._load().keys())
        _consent_cache["mtime"] = m
    return _consent_cache["set"]

BASE = Path(__file__).resolve().parent

STALE_YEARS = 3   # 최근낙찰일이 이보다 오래되면 '오래된 이력'으로 분류(제외는 아님).
                  # 실측: 3년 이상 낙찰 없는 (업체,지역,분야,유형) 조합이 전체의 37%,
                  # 4년 이상은 24% — 그만큼 폐업·이전 등으로 연락이 안 닿을 위험이 있다.
                  # 그렇다고 통째로 빼면 매칭 폭이 절반 가까이 줄어드므로, 리스트엔 남기되
                  # 이메일 발송 체크박스는 기본 해제해 사용자가 확인하고 고를 수 있게 한다.

BANDS = ["~300", "300~500", "500~700", "700~1000", "1000~1500", "1500~"]
_BAND_RANGES = [(0, 300, "~300"), (300, 500, "300~500"), (500, 700, "500~700"),
                (700, 1000, "700~1000"), (1000, 1500, "1000~1500"), (1500, 9e9, "1500~")]


def _load(name, default):
    p = BASE / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def is_stale(last_win, years=STALE_YEARS):
    """최근낙찰일이 years년보다 오래됐으면(또는 아예 없으면) True."""
    if not last_win:
        return True
    try:
        d = datetime.date(int(last_win[:4]), int(last_win[5:7]), int(last_win[8:10]))
    except (ValueError, IndexError):
        return True
    return (datetime.date.today() - d).days > years * 365


print("[vendor_data] 데이터 로딩...")
VIDX = _load("vendor_index.json", {})   # "업체키|지역|분야|유형" -> {업체명,투찰,낙찰,낙찰률,중앙금액,주력세대,최근낙찰일}
PRICE = _load("price_table.json", {})   # "분야|유형|세대구간" -> {n,중앙,p25,p75}
PHONE = _load("phonebook.json", {})     # 정규화명 -> {전화,주소,대표,명}
EMAIL = _load("email_book.json", {})    # 정규화명 -> 이메일
# 메일 서비스가 '종료된' 옛 포털 — 도메인은 아직 살아있어(파킹/리다이렉트) MX 조회는
# 통과하지만 계정이 다 죽어 recipient_address_error로 반송된다. 서비스 종료가 확실한
# 것만 수동 큐레이션한다(천리안 chol/korea 등 '쇠퇴했지만 운영 중'은 제외 — 일부 살아있음).
DEFUNCT_DOMAINS = {
    "empas.com",                 # 2009 네이트 통합, 메일 종료
    "empal.com",                 # 엠팔 종료
    "paran.com",                 # 2012 서비스 종료
    "unitel.co.kr",              # 유니텔 종료
    "hanmir.com",                # 한미르 종료
    "hitel.net", "hitel.com",    # 하이텔 종료
    "freechal.com",              # 프리챌 종료
    "netian.com",                # 네띠앙 종료
    "netsgo.com",                # 넷츠고 종료
}
# 이메일 도메인 MX 사전검사 결과(email_domain_check.py 산출) — 'dead'로 확정된 도메인 +
# 위 종료 서비스. 발송 전에 이 도메인의 이메일을 제외해 반송을 줄인다.
# domain_status.json이 없으면(아직 안 돌렸으면) DEFUNCT_DOMAINS만 거른다.
DEAD_DOMAINS = {d for d, s in _load("domain_status.json", {}).items() if s == "dead"} | DEFUNCT_DOMAINS


def email_deliverable(email):
    """이메일 도메인이 '확실히 죽은' 목록에 없으면 True. 빈 이메일은 False.
    MX 검사를 아직 안 돌렸으면(DEAD_DOMAINS 비어있음) 전부 True로 통과시킨다."""
    e = str(email or "").strip().lower()
    if "@" not in e:
        return False
    return e.rsplit("@", 1)[1] not in DEAD_DOMAINS

BY_KEY = defaultdict(list)              # (지역,분야,유형) -> [후보...] (전량, 캡 없음)
FIELDS, TYPES, SIDOS = set(), set(), set()
for k, v in VIDX.items():
    _, sido, field, typ = k.split("|")
    BY_KEY[(sido, field, typ)].append(v)
    FIELDS.add(field); TYPES.add(typ); SIDOS.add(sido)
for lst in BY_KEY.values():
    # 오래된 이력부터 뒤로 밀고, 그 안에서는 낙찰·낙찰률 순 — 신선하고 강한 후보가 위로.
    lst.sort(key=lambda x: (is_stale(x.get("최근낙찰일")), -x["낙찰"], -x["낙찰률"]))
FIELDS = sorted(FIELDS); TYPES = sorted(TYPES)
SIDOS = sorted(s for s in SIDOS if s and s != "?")
print(f"  매칭키 {len(VIDX):,} / 시세 {len(PRICE):,} / 전화번호부 {len(PHONE):,} / 이메일 {len(EMAIL):,}")


def band_of(h):
    try:
        h = float(h)
    except (TypeError, ValueError):
        return "?"
    for lo, hi, nm in _BAND_RANGES:
        if lo <= h < hi:
            return nm
    return "?"


def price_of(field, typ, band):
    pt = PRICE.get(f"{field}|{typ}|{band}") or PRICE.get(f"{field}|{typ}|?")
    if not pt:
        return None
    return {"중앙": pt["중앙"] / 1e8, "p25": pt["p25"] / 1e8, "p75": pt["p75"] / 1e8, "n": pt["n"]}


def email_of(company_name):
    """(발송에 쓸 이메일, 출처 표시). 쓸 수 있는 이메일이 없으면 ("", "")."""
    key = normalize_company(str(company_name))
    src = es.get(company_name)
    if src and src.get("상태") == "확보" and src.get("이메일"):
        return src["이메일"], src.get("출처유형", "직접수집")
    old = EMAIL.get(key, "")
    if not old:
        return "", ""
    if not SOURCE_ONLY:
        return old, "기존명단"
    if old.strip().lower() in _consented():
        return old, "수신동의"
    return "", ""


def contact_of(company_name):
    b = PHONE.get(normalize_company(str(company_name))) or {}
    email, src = email_of(company_name)
    return {"전화": b.get("전화", ""), "대표": b.get("대표", ""), "주소": b.get("주소", ""),
            "이메일": email, "이메일출처": src}


def search_by_name(query, limit=60):
    """업체명으로 검색 — 모든 지역·분야·유형 낙찰이력을 업체별로 합산해 돌려준다.

    지역·분야·유형을 안 골라도 업체명만으로 우리 DB를 찾을 수 있게 하는 용도.
    수신거부 업체도 제외하지 않고 그대로 포함한다(호출부에서 '수신거부' 표시).
    업체키(정규화명)에 검색어의 정규화 결과가 부분일치하면 잡는다.
    """
    q = normalize_company(str(query or ""))
    if not q:
        return []
    agg = {}
    for k, v in VIDX.items():
        vkey, sido, field, typ = k.split("|")
        if q not in vkey:
            continue
        a = agg.get(vkey)
        if a is None:
            a = agg[vkey] = {"업체명": v["업체명"], "낙찰": 0, "투찰": 0,
                             "분야집합": set(), "지역집합": set(), "최근낙찰일": ""}
        a["낙찰"] += v.get("낙찰", 0)
        a["투찰"] += v.get("투찰", 0)
        a["분야집합"].add(field)
        a["지역집합"].add(sido)
        lw = v.get("최근낙찰일") or ""
        if lw > a["최근낙찰일"]:
            a["최근낙찰일"] = lw
    rows = []
    for a in agg.values():
        b = contact_of(a["업체명"])
        분야 = sorted(a["분야집합"])
        지역 = sorted(s for s in a["지역집합"] if s and s != "?")
        rows.append({
            "업체명": a["업체명"], "낙찰": a["낙찰"], "투찰": a["투찰"],
            "낙찰률": round(a["낙찰"] / a["투찰"] * 100) if a["투찰"] else 0,
            "분야": ", ".join(분야[:4]) + (" 외" if len(분야) > 4 else ""),
            "지역": ", ".join(지역[:4]) + (" 외" if len(지역) > 4 else ""),
            "최근낙찰일": a["최근낙찰일"], "오래된이력": is_stale(a["최근낙찰일"]),
            # 도메인이 죽은 이메일은 화면에 '무효'로 표시(발송에선 이미 제외됨).
            "이메일무효": bool(b.get("이메일") and not email_deliverable(b["이메일"])),
            **b,
        })
    rows.sort(key=lambda r: (-r["낙찰"], -r["낙찰률"]))
    return rows[:limit]


def all_candidates(sido, field, typ):
    """해당 지역×분야×유형에 낙찰 이력이 있는 업체 전량 (연락처 포함, 캡 없음).

    이메일 아웃리치는 전체 대상이라 상위 N개로 자르지 않는다 — 예전 유찰구조 추천(top 8)과
    다른 지점. 다만 최근낙찰일이 STALE_YEARS보다 오래된 업체는 '오래된 이력'으로 표시한다
    (제외하지 않음 — 화면에서 기본 체크만 해제). 수신거부한 업체는 약속대로 아예 뺀다.
    """
    out = []
    for c in BY_KEY.get((sido, field, typ), []):
        b = contact_of(c["업체명"])
        email = b.get("이메일", "")
        if email and unsub.is_unsubscribed(email):
            continue
        # 도메인이 죽은 이메일은 발송하면 반송되므로 여기서 비운다(전화로만 연락).
        if email and not email_deliverable(email):
            b = {**b, "이메일": ""}
        stale = is_stale(c.get("최근낙찰일"))
        out.append({**c, **b, "액션": "전화" if c["낙찰"] >= 10 else "이메일", "오래된이력": stale})
    return out
