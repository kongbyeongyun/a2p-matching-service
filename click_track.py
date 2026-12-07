"""공고문 링크 클릭 추적.

이메일 안 "공고 및 서류 검수 확인" 링크(원래 a2p.kr 공고 페이지로 바로 가던 것)를
우리 서버를 한 번 거치는 리다이렉트로 바꾼다 — 클릭한 업체를 기록한 다음
실제 a2p.kr 페이지로 302 리다이렉트한다. 수신거부(unsubscribe.py)와 같은
link_crypto 암호화 방식을 쓴다.
"""
import json
import datetime
from urllib.parse import quote

import link_crypto
from config import DATA_DIR

LOG_PATH = DATA_DIR / "click_log.jsonl"


def link_for(real_url, base_url, bid_num="", company_name="", email="", is_test=False):
    token = link_crypto.encode({
        "url": real_url, "bidNum": bid_num, "업체명": company_name, "이메일": email,
        "테스트": is_test,
    })
    return f"{base_url.rstrip('/')}/click?t={quote(token)}"


def resolve(token):
    """토큰 → (실제 URL, 기록용 dict). 위조·형식오류면 (None, None)."""
    data = link_crypto.decode(token)
    if not data or not data.get("url"):
        return None, None
    return data["url"], data


def log_click(data):
    rec = {
        "ts": datetime.datetime.now().isoformat(timespec="seconds"),
        "bidNum": data.get("bidNum", ""),
        "업체명": data.get("업체명", ""),
        "이메일": data.get("이메일", ""),
    }
    with LOG_PATH.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")


def stats():
    """{'총클릭':n, '고유업체':n} — 이메일 기준(없으면 업체명)으로 중복 제거."""
    result = {"총클릭": 0, "고유업체": 0}
    if not LOG_PATH.exists():
        return result
    companies = set()
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        result["총클릭"] += 1
        key = r.get("이메일") or r.get("업체명")
        if key:
            companies.add(key)
    result["고유업체"] = len(companies)
    return result
