"""수의계약 원장 수집 (15057758 ApHusPrvCntrNoticeInfoOfferServiceV2).

입찰 유찰 후 K-APT 밖으로 사라지는 계약(5년간 약 5만건 추정)이 여기 공개된다.
계약업체명·대표자·주소·전화 + 실제 계약기간(pcStDate/pcEdDate) + 계약금액까지
기간 조회로 통째로 온다 — 참여업체 API처럼 건당 1호출이 아니다.

    python suui.py --start 20210716 --end 20260716 --out cache_suui.jsonl
"""
import json
import argparse
import datetime
from pathlib import Path

from collect import _get, _items, month_ranges, CallBudget
from config import MY_KEY

SUUI_HOST = "https://apis.data.go.kr/1613000/ApHusPrvCntrNoticeInfoOfferServiceV2"
SUUI_OP   = "getCntrctDeSearchV2"        # 계약일 기준 기간 조회
CACHE = Path(__file__).parent / "cache_suui.jsonl"


def fetch(start, end, budget=None, out_path=CACHE):
    """계약일 기준 월 단위 페이징. 파일에 append하며 pcNum으로 dedupe."""
    out_path = Path(out_path)
    seen = set()
    if out_path.exists():
        for line in out_path.open(encoding="utf-8"):
            try:
                seen.add(str(json.loads(line).get("pcNum")))
            except json.JSONDecodeError:
                continue
        print(f"■ 수의계약 캐시 {len(seen):,}건")

    n_new = 0
    with out_path.open("a", encoding="utf-8") as fp:
        for ms, me in month_ranges(start, end):
            page = 1
            while True:
                data = _get(f"{SUUI_HOST}/{SUUI_OP}",
                            {"serviceKey": MY_KEY, "pageNo": str(page),
                             "numOfRows": "5000", "type": "json",
                             "startDate": ms, "endDate": me},
                            budget, interval=0.5)
                items, total = _items(data)
                fresh = 0
                for it in items:
                    pc = str(it.get("pcNum"))
                    if pc in seen:
                        continue
                    seen.add(pc)
                    fp.write(json.dumps(it, ensure_ascii=False) + "\n")
                    fresh += 1
                n_new += fresh
                fp.flush()
                print(f"  수의계약 {ms[:7]} p{page}: {len(items)}건 중 신규 {fresh} "
                      f"(총 {total:,})", flush=True)
                if not items or page * 5000 >= total or len(items) < 5000:
                    break
                page += 1
    print(f"■ 수의계약 신규 {n_new:,}건 (누계 {len(seen):,}건) → {out_path.name}")
    return out_path


if __name__ == "__main__":
    today = datetime.date.today()
    ap = argparse.ArgumentParser(description="수의계약 원장 수집")
    ap.add_argument("--start", default=(today - datetime.timedelta(days=365 * 5)).strftime("%Y%m%d"))
    ap.add_argument("--end", default=today.strftime("%Y%m%d"))
    ap.add_argument("--out", default=str(CACHE))
    a = ap.parse_args()
    fetch(a.start, a.end, CallBudget(), a.out)
