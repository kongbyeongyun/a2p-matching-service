"""전량 수집 — 운영계정 전환 후 이것 하나로 5년치를 끝낸다.

    python 전량수집.py                        # 개발계정 (API별 1만/일)
    python 전량수집.py --daily-limit 100000   # 운영계정 승인 후

하는 일 (모두 캐시 기반이라 몇 번을 다시 실행해도 이어서 진행):
  [1] 단지 기본정보 나머지     (팩스·전화·세대수·준공)     기본정보 API
  [2] 참여업체 5년 전량        (낙찰 17.4만건)             결과공지 API
  [3] 수의계약 5년 나머지      (기간조회라 저렴)           수의계약 API
  [4] 엑셀 재생성              단지목록 3년 + 투찰업체 5년(수의계약 합류)

한도는 API별로 따로 계산되므로 budget도 API별로 분리한다.
한도에 걸리면 그 단계만 멈추고 다음 단계로 넘어간다 — 다음날 재실행하면 이어짐.
"""
import json
import argparse
import datetime
import subprocess
import sys
from pathlib import Path

import collect
import aptinfo
import aptlist
import suui as suui_mod
from collect import CallBudget, QuotaExceeded
from config import WON_STATES

HERE = Path(__file__).parent
PY = sys.executable
LEDGER = HERE / "cache_notices_5y.jsonl"


def main():
    today = datetime.date.today()
    ap = argparse.ArgumentParser(description="전량 수집")
    ap.add_argument("--daily-limit", type=int, default=10_000,
                    help="API별 일일 한도 (운영계정 승인 후 100000)")
    ap.add_argument("--years", type=int, default=5)
    a = ap.parse_args()
    start = (today - datetime.timedelta(days=365 * a.years)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")

    notices = []
    for line in open(LEDGER, encoding="utf-8"):
        try:
            notices.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    print(f"■ 원장 {len(notices):,}건 로드\n")

    print("━━ [1] 단지 기본정보 나머지 ━━")
    codes = sorted({str(n["aptCode"]) for n in notices if n.get("aptCode")}
                   | set(aptlist.fetch()))
    try:
        aptinfo.fetch(codes, CallBudget(limit=a.daily_limit, margin=200))
    except QuotaExceeded as ex:
        print(f"  ⚠ {ex}")

    print("\n━━ [2] 참여업체 5년 전량 ━━")
    won = [str(n["bidNum"]) for n in notices if str(n.get("bidState")) in WON_STATES]
    print(f"  대상 {len(won):,}건")
    try:
        collect.fetch_participants(won, HERE / "cache_participants.jsonl",
                                   CallBudget(limit=a.daily_limit, margin=200))
    except QuotaExceeded as ex:
        print(f"  ⚠ {ex}")

    print("\n━━ [3] 수의계약 5년 나머지 ━━")
    try:
        suui_mod.fetch(start, end, CallBudget(limit=a.daily_limit, margin=200))
    except QuotaExceeded as ex:
        print(f"  ⚠ {ex}")

    print("\n━━ [4] 엑셀 재생성 ━━")
    subprocess.run([PY, str(HERE / "단지목록.py"), "--years", "3",
                    "--ledger", str(LEDGER),
                    "--out", str(HERE / "단지목록_3년_갱신.xlsx")], check=False)
    subprocess.run([PY, str(HERE / "투찰업체_데이터.py"),
                    "--ledger", str(LEDGER),
                    "--suui", str(HERE / "cache_suui.jsonl"),
                    "--start", start, "--end", end,
                    "--out", str(HERE / f"투찰업체_데이터_{a.years}년.xlsx")], check=False)
    print("\n■ 전량 수집 사이클 완료 — 한도로 미완이면 내일 같은 명령으로 재실행")


if __name__ == "__main__":
    main()
