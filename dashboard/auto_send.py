"""매칭 업체 자동 발송 — 하루 한 번(평일 오전) 서버 크론이 돌린다.

화면의 '발송' 버튼과 똑같은 서버 경로(/send-mail)를 그대로 호출한다. 그래서 아래
안전장치가 사람이 누를 때와 100% 동일하게 적용된다.
  · 현장설명회가 이미 지난 공고는 발송 차단
  · 미동의 업체 발송 빈도 제한 (하루 1회·주 5회)
  · 수신동의 업체는 광고 템플릿, 미동의 업체는 정보성 템플릿 자동 분기
  · 수신거부 업체 제외 (매칭 단계에서 이미 빠짐)
  · 발송 기록(sent_log) 남김 → 화면에 '발송됨' 표시

자동 발송 대상 = 화면에서 '기본 체크'되는 업체와 같다.
  이메일 있음 · '관련성 낮음' 아님 · '오래된 이력' 아님 · 이 공고에 이미 보낸 업체 아님

발송 범위 = '직전 발송일 이후 새로 올라온 공고'만 (AUTO_ONLY_NEW, 기본 켬)
  평일 오전에 '전 영업일 ~ 어제' 공고일의 공고만 보낸다. 월요일은 금·토·일 공고,
  화~금은 전날 공고. 그보다 오래된 공고는 이미 보낼 기회가 있었던 것으로 보고 버린다
  (첫 가동일에 밀린 공고가 한꺼번에 나가는 일도 없다). 오늘 올라온 공고는 내일 나간다.

추가 안전장치(자동 발송 전용)
  · 현장설명회가 있으면 현장설명회까지, 없으면 마감까지 MIN_LEAD_DAYS일 미만 남은
    공고는 건너뜀. 현장설명회 불참은 투찰 불이익이라, 메일 받고 일정을 잡아 참석할
    시간이 있어야 의미가 있다(이미 지난 현장설명회는 /send-mail이 따로 막는다).
  · 하루 총 발송 상한 AUTO_DAILY_MAX (기본 3,000통)
  · 데이터 폴더에 auto_send_off 파일이 있으면 아무것도 안 하고 종료(긴급 정지)
  · 끝나면 요약을 AUTO_REPORT_TO(또는 데이터 폴더 auto_report_to.txt) 주소로 메일 발송(비우면 안 보냄)

    docker exec -w /app/dashboard a2p python3 auto_send.py --dry-run   # 보낼 대상만 계산
    docker exec -w /app/dashboard a2p python3 auto_send.py             # 실제 발송
"""
import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as A                       # noqa: E402
import mailer                         # noqa: E402
import send_log                       # noqa: E402
from config import DATA_DIR           # noqa: E402

MIN_LEAD_DAYS = int(os.environ.get("AUTO_MIN_LEAD_DAYS") or "2")
DAILY_MAX = int(os.environ.get("AUTO_DAILY_MAX") or "3000")
# 요약 메일 받을 주소: 환경변수 또는 데이터 폴더의 auto_report_to.txt(저장소 제외)
_rt = Path(DATA_DIR) / "auto_report_to.txt"
REPORT_TO = (os.environ.get("AUTO_REPORT_TO")
             or (_rt.read_text(encoding="utf-8").strip() if _rt.exists() else ""))
ONLY_NEW = os.environ.get("AUTO_ONLY_NEW", "1") != "0"
# 자동 발송 시작일(KST). 이 날짜 전에는 크론이 돌아도 아무것도 안 보낸다.
START_DATE = A.AUTO_START_DATE
KILL = Path(DATA_DIR) / "auto_send_off"
RUN_LOG = Path(DATA_DIR) / "auto_send_log.jsonl"


def _days_left(마감일시):
    """'YYYY-MM-DD HH:MM…' 형태 일시까지 남은 일수. 못 읽으면 99(안 막음)."""
    k = A._deadline_key(마감일시)
    if len(k) < 12:
        return 99
    dl = datetime.datetime.strptime(k, "%Y%m%d%H%M")
    now = datetime.datetime.strptime(A._now_kst_key(), "%Y%m%d%H%M")
    return (dl - now).total_seconds() / 86400


def window(today):
    """보낼 공고일 범위 (시작, 끝) — 직전 평일 ~ 어제. 월요일이면 금~일."""
    return A.send_window(today)


def plan(today=None):
    """공고별 발송 대상 계산. 마감 임박한 공고부터 처리한다."""
    bids = A.drop_expired(A.get_open_bids(force=True))
    sent = send_log.sent_map()
    out = []
    skipped = {"이전 공고(이미 발송 기회 지남)": 0, "오늘 올라온 공고(내일 발송)": 0,
               "현장설명회 지남": 0, f"현장설명회 {MIN_LEAD_DAYS}일 미만": 0,
               f"마감 {MIN_LEAD_DAYS}일 미만": 0, "대상 업체 없음": 0}
    today = today or datetime.datetime.strptime(A._now_kst_key()[:8], "%Y%m%d").date()
    w0, w1 = window(today)
    for b in bids:
        if ONLY_NEW:
            d = str(b.get("공고일") or "")
            if d and d < w0.isoformat():
                skipped["이전 공고(이미 발송 기회 지남)"] += 1
                continue
            if d and d > w1.isoformat():
                skipped["오늘 올라온 공고(내일 발송)"] += 1
                continue
        if A.briefing_passed(b):
            skipped["현장설명회 지남"] += 1
            continue
        left = _days_left(b.get("마감일시"))
        brief = str(b.get("현장설명회") or "")
        if brief and brief != "없음":
            bl = _days_left(brief)
            if bl < MIN_LEAD_DAYS:
                skipped[f"현장설명회 {MIN_LEAD_DAYS}일 미만"] += 1
                continue
            left = min(left, bl)          # 처리 순서도 '먼저 닥치는 날' 기준
        if left < MIN_LEAD_DAYS:
            skipped[f"마감 {MIN_LEAD_DAYS}일 미만"] += 1
            continue
        already = sent.get(str(b.get("bidNum")), {})
        rec = [{"업체명": c["업체명"], "이메일": c["이메일"]}
               for c in A.matches_for(b)
               if c.get("이메일") and not c.get("관련성낮음") and not c.get("오래된이력")
               and c["이메일"] not in already]
        if not rec:
            skipped["대상 업체 없음"] += 1
            continue
        out.append((left, b, rec))
    out.sort(key=lambda x: x[0])
    return out, skipped


def _ctx(b):
    return {"번호": b.get("번호"), "bidNum": b.get("bidNum"), "단지명": b.get("단지명"),
            "공고명": b.get("공고명"), "마감일시": b.get("마감일시"), "링크": b.get("링크"),
            "현장설명회": b.get("현장설명회", "없음"), "지역": b.get("지역"),
            "분야": b.get("분야"), "유형": b.get("유형")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="보내지 않고 대상만 계산")
    ap.add_argument("--date", help="(dry-run 점검용) 이 날짜에 돈다고 가정 YYYY-MM-DD")
    args = ap.parse_args()
    if args.date and not args.dry_run:
        print("--date는 --dry-run과 함께만 쓸 수 있습니다.")
        return
    started = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")

    today_kst = datetime.datetime.strptime(A._now_kst_key()[:8], "%Y%m%d").date().isoformat()
    if not args.dry_run and today_kst < START_DATE:
        print(f"■ 자동 발송 시작일({START_DATE}) 전이라 건너뜁니다.")
        return
    if KILL.exists():
        print(f"■ 긴급 정지 파일({KILL.name})이 있어 자동 발송을 건너뜁니다.")
        return
    if not mailer.configured():
        print("■ 메일 계정이 설정되지 않아 중단합니다.")
        return

    today = datetime.date.fromisoformat(args.date) if args.date else None
    todo, skipped = plan(today)
    if ONLY_NEW:
        w0, w1 = window(today or datetime.datetime.strptime(A._now_kst_key()[:8], "%Y%m%d").date())
        print(f"■ 발송 범위: 공고일 {w0} ~ {w1}")
    total_rec = sum(len(r) for _, _, r in todo)
    print(f"■ 발송 대상 공고 {len(todo)}건 · 대상 업체 연인원 {total_rec:,}곳 · 건너뛴 공고 {skipped}")
    if args.dry_run:
        for left, b, rec in todo[:15]:
            print(f"   공고일 {b.get('공고일')} · {left:4.1f}일 남음 · {len(rec):>4}곳 · 현설 {str(b.get('현장설명회') or '없음')[:16]:<16} · "
                  f"[{b['분야']}] {b['단지명'][:12]} | {b['공고명'][:26]}")
        return

    client = A.app.test_client()
    with client.session_transaction() as s:
        s["ok"] = True
    tot = {"성공": 0, "실패": 0, "건너뜀": 0}
    per_bid, budget = [], DAILY_MAX
    for left, b, rec in todo:
        if budget <= 0:
            break
        rec = rec[:budget]
        r = client.post("/send-mail", json={"recipients": rec, "bid": _ctx(b)})
        d = r.get_json() or {}
        if not d.get("ok"):
            per_bid.append((b, 0, 0, 0, d.get("error", "오류")))
            continue
        ok, fail, skip = d.get("성공", 0), d.get("실패", 0), d.get("건너뜀", 0)
        tot["성공"] += ok; tot["실패"] += fail; tot["건너뜀"] += skip
        budget -= ok + fail
        per_bid.append((b, ok, fail, skip, ""))
        time.sleep(0.5)

    print(f"■ 완료 — 성공 {tot['성공']:,} · 실패 {tot['실패']:,} · 빈도제한 건너뜀 {tot['건너뜀']:,}")
    with RUN_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": started, **tot, "공고": len(per_bid),
                            "건너뛴공고": skipped}, ensure_ascii=False) + "\n")

    if REPORT_TO:
        lines = [f"자동 발송 결과 ({started})", "",
                 f"성공 {tot['성공']:,}통 · 실패 {tot['실패']:,}통 · 빈도제한으로 건너뜀 {tot['건너뜀']:,}곳",
                 f"처리 공고 {len(per_bid)}건 · 건너뛴 공고: " +
                 ", ".join(f"{k} {v}건" for k, v in skipped.items()), "", "공고별:"]
        for b, ok, fail, skip, err in per_bid:
            lines.append(f"- {b['단지명']} | {b['공고명']} → 성공 {ok} · 실패 {fail} · 건너뜀 {skip}"
                         + (f" ({err})" if err else ""))
        if tot["실패"]:
            lines += ["", "※ 실패가 있습니다. 매칭서비스 발송 기록을 확인해 주세요."]
        try:
            mailer.send_mail(REPORT_TO, f"[매칭 자동발송] 성공 {tot['성공']:,}통 · 실패 {tot['실패']:,}통",
                             "\n".join(lines), to_name="관리자")
        except Exception as e:
            print(f"   요약 메일 실패: {e}")


if __name__ == "__main__":
    main()
