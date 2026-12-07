"""직접 확인해 모은 업체 이메일과 그 출처 기록 (DATA_DIR/email_sources.json).

2026-11-26 결정: 자동발송은 '출처가 기록된 이메일'과 '광고 수신동의 업체'에만 보낸다.
기존 연락처 파일(email_book.json)의 이메일은 수신동의 업체만 쓴다.
민원이 오면 이 파일의 출처유형·출처URL을 그대로 사실대로 안내한다.

수집은 사람이 대시보드 '이메일 수집' 화면에서 직접 한다(업체 홈페이지·협회 명부 등
공개된 업무용 이메일을 보고 붙여넣기). 홈페이지에서 프로그램으로 이메일을 자동
수집하는 기능은 만들지 않는다 — 정보통신망법 제50조의2 위반이다.

레코드(키 = config.normalize_company(업체명), 전화번호부와 같은 키)
  상태 '확보': 업체명·이메일·출처유형·출처URL·메모·수집일시
  상태 '없음': 찾아봤지만 공개된 이메일이 없음 → 수집 화면에서 다시 안 띄운다
"""
import datetime
import json
import re
import threading

from config import DATA_DIR, normalize_company

PATH = DATA_DIR / "email_sources.json"
SOURCE_TYPES = ["업체 홈페이지", "협회·단체 회원 명부", "업체 블로그·SNS", "공공기관 공개자료", "기타 공개자료"]
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

_lock = threading.Lock()
_cache = {"mtime": None, "data": {}}


def _load():
    try:
        m = PATH.stat().st_mtime
    except OSError:
        return {}
    if _cache["mtime"] != m:
        try:
            _cache["data"] = json.loads(PATH.read_text(encoding="utf-8"))
        except ValueError:
            _cache["data"] = {}
        _cache["mtime"] = m
    return _cache["data"]


def _write(data):
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PATH)


def _now():
    return datetime.datetime.now().isoformat(sep=" ", timespec="seconds")


def get(company_name):
    return _load().get(normalize_company(str(company_name or "")))


def save_email(company_name, email, source_type, source_url, memo=""):
    """검증 후 저장. 문제가 있으면 오류 문구(str), 성공이면 None."""
    email = (email or "").strip()
    source_url = (source_url or "").strip()
    if not EMAIL_RE.match(email):
        return "이메일 형식이 올바르지 않습니다."
    if source_type not in SOURCE_TYPES:
        return "출처 유형을 골라 주세요."
    if not source_url.startswith(("http://", "https://")):
        return "이메일을 확인한 페이지 주소(http로 시작)를 넣어 주세요."
    key = normalize_company(str(company_name or ""))
    if not key:
        return "업체명이 없습니다."
    with _lock:
        data = dict(_load())
        data[key] = {"업체명": company_name, "상태": "확보", "이메일": email,
                     "출처유형": source_type, "출처URL": source_url,
                     "메모": (memo or "").strip(), "수집일시": _now()}
        _write(data)
    return None


def mark_none(company_name, memo=""):
    key = normalize_company(str(company_name or ""))
    if not key:
        return "업체명이 없습니다."
    with _lock:
        data = dict(_load())
        data[key] = {"업체명": company_name, "상태": "없음", "메모": (memo or "").strip(),
                     "수집일시": _now()}
        _write(data)
    return None


def all_records():
    return sorted(_load().values(), key=lambda r: r.get("수집일시", ""), reverse=True)


def stats():
    recs = _load().values()
    return {"확보": sum(1 for r in recs if r.get("상태") == "확보"),
            "없음": sum(1 for r in recs if r.get("상태") == "없음")}
