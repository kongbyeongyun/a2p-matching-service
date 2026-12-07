"""광고성 정보 수신동의 목록 — 이메일 안 '공고 바로가기'를 누른 업체가
공고로 넘어가기 전에 광고 수신동의를 하도록 하고, 동의한 업체를 여기 쌓는다.

이렇게 모은 '동의 업체' DB가 앞으로 A2P 측 홍보성(광고성) 메일을 합법적으로
보낼 수 있는 발송 대상이 된다. 저장 방식은 수신거부(unsubscribe.py)와 똑같이
이메일 주소를 키로 하는 JSON 한 파일 — DATA_DIR(볼륨 마운트)에 둬서 재배포해도
유지된다.

수신거부와의 관계: 광고 수신동의를 했더라도 나중에 수신거부를 누르면 광고성
발송 대상에서도 빼야 한다(발송 단계에서 unsubscribe 목록을 함께 확인).
"""
import json
import datetime

from config import normalize_company, DATA_DIR

LIST_PATH = DATA_DIR / "marketing_consent.json"
# 동의 없이 '동의 없이 공고 보기'로 넘어간(=열람한) 업체. 동의 DB와 분리해서,
# 나중에 '봤지만 동의 안 한' 층에 대한 별도 리마케팅/후속 안내에 참고한다.
DECLINED_PATH = DATA_DIR / "consent_declined.json"


def _norm(email):
    return (email or "").strip().lower()


def _load(path=LIST_PATH):
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def is_consented(email):
    return _norm(email) in _load()


def add(email, company_name="", bid_num=""):
    """동의 기록. 이미 있으면 최초 동의일시는 보존하고 마지막 갱신만 남긴다."""
    key = _norm(email)
    if not key:
        return
    data = _load()
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    prev = data.get(key) or {}
    data[key] = {
        "업체명": company_name or prev.get("업체명", ""),
        "정규화키": normalize_company(company_name or prev.get("업체명", "")),
        "동의일시": prev.get("동의일시", now),   # 최초 동의 시각 보존
        "최근확인": now,
        "경로공고": bid_num or prev.get("경로공고", ""),
    }
    LIST_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def log_declined(email, company_name="", bid_num=""):
    """'동의 없이 공고 보기'로 넘어간 업체 기록. 동의한 업체는 여기 안 남긴다(호출부에서
    이미 is_consented면 제외). 최초 열람일시는 보존한다."""
    key = _norm(email)
    if not key:
        return
    data = _load(DECLINED_PATH)
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    prev = data.get(key) or {}
    data[key] = {
        "업체명": company_name or prev.get("업체명", ""),
        "열람일시": prev.get("열람일시", now),
        "최근열람": now,
        "경로공고": bid_num or prev.get("경로공고", ""),
    }
    DECLINED_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def stats():
    """{'동의업체': n, '미동의열람': n} — 홈 KPI용."""
    return {"동의업체": len(_load()), "미동의열람": len(_load(DECLINED_PATH))}


def all_records():
    """화면 표시용 — 최근 동의순."""
    rows = [{"이메일": email, "업체명": info.get("업체명", ""),
             "동의일시": info.get("동의일시", ""), "경로공고": info.get("경로공고", "")}
            for email, info in _load().items()]
    return sorted(rows, key=lambda r: r["동의일시"], reverse=True)


def declined_records():
    """동의 없이 열람한 업체 — 최근 열람순. (동의로 전환된 업체는 제외해서 보여준다)"""
    consented = set(_load().keys())
    rows = [{"이메일": email, "업체명": info.get("업체명", ""),
             "열람일시": info.get("열람일시", ""), "경로공고": info.get("경로공고", "")}
            for email, info in _load(DECLINED_PATH).items() if email not in consented]
    return sorted(rows, key=lambda r: r["열람일시"], reverse=True)
