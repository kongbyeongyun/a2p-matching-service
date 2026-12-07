"""이메일 발송 이력 로그 — 대시보드에서 실제로 보낸 메일을 jsonl로 남긴다.

home() KPI(총 발송·발송업체 수·오늘 발송) 계산에 쓰고, 나중에 "같은 공고에
이미 보낸 업체 재발송 방지" 같은 기능에도 이 로그를 재사용할 수 있다.
"""
import json
import datetime

from config import DATA_DIR

LOG_PATH = DATA_DIR / "sent_log.jsonl"


def log_send(bid_ctx, recipient, result, reason=""):
    rec = {
        "ts": datetime.datetime.now().isoformat(timespec="seconds"),
        "bidNum": (bid_ctx or {}).get("bidNum", ""),
        "단지명": (bid_ctx or {}).get("단지명", ""),
        "지역": (bid_ctx or {}).get("지역", ""),
        "분야": (bid_ctx or {}).get("분야", ""),
        "업체명": recipient.get("업체명", ""),
        "이메일": recipient.get("이메일", ""),
        "결과": result,
        "사유": reason,
    }
    with LOG_PATH.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load_stats():
    """{'총발송':n, '고유업체':n, '오늘':n} — 성공 건만 집계."""
    stats = {"총발송": 0, "고유업체": 0, "오늘": 0}
    if not LOG_PATH.exists():
        return stats
    today = datetime.date.today().isoformat()
    companies = set()
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("결과") != "성공":
            continue
        stats["총발송"] += 1
        companies.add(r.get("업체명"))
        if str(r.get("ts", "")).startswith(today):
            stats["오늘"] += 1
    stats["고유업체"] = len(companies)
    return stats


def send_counts():
    """업체별 성공 발송 '횟수' — {'by_email': {이메일: n}, 'by_company': {업체명: n}}.

    업체DB 화면에서 '이 업체에 우리가 메일 몇 번 보냈나'를 보여주는 데 쓴다.
    이메일이 있으면 이메일 기준, 없으면 업체명 기준으로 센다.
    """
    by_email, by_company = {}, {}
    if not LOG_PATH.exists():
        return {"by_email": by_email, "by_company": by_company}
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("결과") != "성공":
            continue
        email = r.get("이메일") or ""
        company = r.get("업체명") or ""
        if email:
            by_email[email] = by_email.get(email, 0) + 1
        if company:
            by_company[company] = by_company.get(company, 0) + 1
    return {"by_email": by_email, "by_company": by_company}


def count_today(email):
    """오늘(자정 기준) 이 이메일로 '성공' 발송한 횟수 — 일 발송 한도용.

    롤링 24시간이 아니라 달력 날짜로 세는 이유: 화면의 '발송됨 8/3' 표시가 날짜
    단위라 24시간 기준과 어긋나 "어제 보낸 건데 왜 막히지?"라는 혼란이 실제로
    있었다. 자정 초기화가 사람의 '오늘 보냈나' 판단과 일치한다. 밤 11시대·새벽
    연속 발송 위험은 광고성 메일 야간(21~08시) 발송이 법으로 제한돼 실질적으로
    없다. 주간 한도(count_recent 7일)는 몰아보내기 완충을 위해 롤링을 유지한다.
    서버·컨테이너 시간대는 KST라 datetime.now()가 곧 한국 날짜다.
    """
    if not LOG_PATH.exists():
        return 0
    e = (email or "").strip().lower()
    if not e:
        return 0
    today = datetime.date.today().isoformat()      # "YYYY-MM-DD"
    n = 0
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("결과") != "성공":
            continue
        if (r.get("이메일") or "").strip().lower() != e:
            continue
        if str(r.get("ts", ""))[:10] == today:
            n += 1
    return n


def count_recent(email, days):
    """최근 days일 내 이 이메일로 '성공' 발송한 횟수 — 주 발송 한도용(롤링)."""
    if not LOG_PATH.exists():
        return 0
    e = (email or "").strip().lower()
    if not e:
        return 0
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(timespec="seconds")
    n = 0
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("결과") != "성공":
            continue
        if (r.get("이메일") or "").strip().lower() != e:
            continue
        if str(r.get("ts", "")) >= cutoff:      # ISO 문자열이라 사전식 비교 = 시간 비교
            n += 1
    return n


def sent_map():
    """공고(bidNum)별로 이미 '성공' 발송한 이메일 → 최신 발송시각(ISO 문자열).

    {bidNum: {이메일: ts, ...}} — 대시보드 목록의 '발송됨'·발송일시 표시와,
    상세 업체표에서 이미 보낸 업체를 가려 재발송을 막는 데 쓴다. 같은 업체에
    두 번 이상 보냈으면 가장 최근 시각을 남긴다.
    """
    m = {}
    if not LOG_PATH.exists():
        return m
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("결과") != "성공":
            continue
        bn = str(r.get("bidNum") or "")
        if not bn:
            continue
        email = r.get("이메일") or ""
        ts = str(r.get("ts") or "")
        cur = m.setdefault(bn, {}).get(email)
        if cur is None or ts > cur:
            m[bn][email] = ts
    return m
