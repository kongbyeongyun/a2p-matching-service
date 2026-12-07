"""메일 열람(오픈) 추적 — 투명 픽셀.

NCP Cloud Outbound Mailer는 발송 성공/실패(수신 서버 전달 여부)만 알려주고
실제로 사람이 메일을 열었는지는 안 준다(getMail API의 received 필드는
"전달 여부"이지 "열람 여부"가 아님 — 공식 문서로 확인함). 그래서 이메일
본문 맨 끝에 눈에 안 보이는 1x1 이미지를 심어두고, 메일 클라이언트가 그
이미지를 불러오는 순간(=메일을 열어 이미지 표시가 켜진 순간)을 우리 서버가
감지해서 기록한다. 업계 표준 방식(트래킹 픽셀)이고 unsubscribe.py·
click_track.py와 같은 link_crypto 암호화 토큰을 쓴다.

한계: 수신자의 메일 클라이언트가 이미지 자동 로드를 꺼두면(일부 보안 설정)
실제로 열었어도 기록이 안 남는다 — 오픈율은 "최소 이만큼은 확실히 열어봤다"는
하한값으로 해석해야 한다(업계 공통 한계, NCP만의 문제가 아님).
"""
import json
import datetime
from urllib.parse import quote

import link_crypto
from config import DATA_DIR

LOG_PATH = DATA_DIR / "open_log.jsonl"

# 1x1 투명 GIF — 업계에서 흔히 쓰는 최소 크기 트래킹 픽셀 바이트 그대로.
PIXEL_GIF = bytes.fromhex(
    "47494638396101000100800000000000ffffff21f90401000000002c00000000"
    "010001000002024401003b"
)


def pixel_url(bid_num, base_url, company_name="", email="", is_test=False):
    token = link_crypto.encode({
        "bidNum": bid_num, "업체명": company_name, "이메일": email, "테스트": is_test,
    })
    return f"{base_url.rstrip('/')}/open?t={quote(token)}"


def resolve(token):
    """토큰 → 기록용 dict. 위조·형식오류면 None."""
    return link_crypto.decode(token)


def log_open(data):
    rec = {
        "ts": datetime.datetime.now().isoformat(timespec="seconds"),
        "bidNum": data.get("bidNum", ""),
        "업체명": data.get("업체명", ""),
        "이메일": data.get("이메일", ""),
    }
    with LOG_PATH.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")


def stats():
    """{'총오픈':n, '고유업체':n} — 이메일 기준(없으면 업체명)으로 중복 제거."""
    result = {"총오픈": 0, "고유업체": 0}
    if not LOG_PATH.exists():
        return result
    companies = set()
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        result["총오픈"] += 1
        key = r.get("이메일") or r.get("업체명")
        if key:
            companies.add(key)
    result["고유업체"] = len(companies)
    return result
