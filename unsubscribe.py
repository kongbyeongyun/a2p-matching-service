"""수신거부(원클릭) — 암호화 토큰 발급·검증 + 수신거부 목록 관리.

이메일 주소를 URL에 평문으로 싣지 않는다 — 업체명·이메일을 암호화한 토큰
하나(`t`)만 링크에 남는다(link_crypto 공통 모듈, click_track.py와 같은 키 공유).
서버가 그 토큰을 복호화해서 누구인지 알아낸다.

주의: UNSUB_SECRET(link_crypto.SECRET)을 바꾸면 그 전에 보낸 메일의 수신거부
링크는 전부 무효가 된다(복호화가 안 돼 "처리할 수 없습니다"로 뜬다) — 운영
배포 전 한 번 정하고 고정한다.
"""
import json
import datetime
from urllib.parse import quote

import link_crypto
from config import normalize_company, DATA_DIR

LIST_PATH = DATA_DIR / "unsubscribed.json"


def _norm(email):
    return (email or "").strip().lower()


def link_for(email, base_url, company_name=""):
    token = link_crypto.encode({"email": _norm(email), "업체명": company_name})
    return f"{base_url.rstrip('/')}/unsubscribe?t={quote(token)}"


def decode_token(token):
    """토큰 → (email, 업체명). 위조·만료·형식오류면 (None, None)."""
    data = link_crypto.decode(token)
    if not data or not data.get("email"):
        return None, None
    return data["email"], data.get("업체명", "")


def _load():
    if not LIST_PATH.exists():
        return {}
    try:
        return json.loads(LIST_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def is_unsubscribed(email):
    return _norm(email) in _load()


def add(email, company_name=""):
    data = _load()
    data[_norm(email)] = {
        "업체명": company_name, "정규화키": normalize_company(company_name),
        "ts": datetime.datetime.now().isoformat(sep=" ", timespec="seconds"),
    }
    LIST_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def remove(email):
    """수신거부 취소 — 실수로 눌렀거나 관리자가 되돌리고 싶을 때. 목록에 없으면 조용히 무시."""
    data = _load()
    data.pop(_norm(email), None)
    LIST_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def all_unsubscribed_emails():
    return set(_load().keys())


def all_records():
    """화면 표시용 — 최근 수신거부순."""
    rows = [{"이메일": email, "업체명": info.get("업체명", ""), "수신거부일시": info.get("ts", "")}
            for email, info in _load().items()]
    return sorted(rows, key=lambda r: r["수신거부일시"], reverse=True)
