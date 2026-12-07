"""전국 단지 목록 (15057332 AptListService3) — K-APT 등록 단지 전체.

getTotalAptList3가 kaptCode·kaptName·bjdCode·as1(시도)·as2(시군구)·as3(읍면동)을
페이지당 5,000건씩 준다. 전국 22,240단지 = 5호출. 지역 매핑은 이걸로 끝나고,
기본정보 API(단지당 1호출)는 팩스·세대수·준공에만 쓴다.
"""
import json
from pathlib import Path

from collect import _get
from config import MY_KEY

APT_LIST_API = "https://apis.data.go.kr/1613000/AptListService3/getTotalAptList3"
CACHE = Path(__file__).parent / "cache_aptlist.json"

SIDO_SHORT = {"서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구",
              "인천광역시": "인천", "광주광역시": "광주", "대전광역시": "대전",
              "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기",
              "강원도": "강원", "강원특별자치도": "강원", "충청북도": "충북",
              "충청남도": "충남", "전라북도": "전북", "전북특별자치도": "전북",
              "전라남도": "전남", "경상북도": "경북", "경상남도": "경남",
              "제주특별자치도": "제주", "전남광주통합특별시": "전남광주"}


def fetch(budget=None, refresh=False):
    """{kaptCode: {kaptName, 시도, 시군구, 읍면동, bjdCode}}. 파일 캐시."""
    if CACHE.exists() and not refresh:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    out, page = {}, 1
    while True:
        data = _get(APT_LIST_API,
                    {"serviceKey": MY_KEY, "pageNo": str(page),
                     "numOfRows": "5000", "type": "json"},
                    budget, interval=0.2)
        body = data.get("response", {}).get("body", {})
        items = body.get("items") or []
        for it in items:
            out[it["kaptCode"]] = {
                "kaptName": it.get("kaptName"),
                "시도": SIDO_SHORT.get(it.get("as1") or "", it.get("as1") or "?"),
                "시군구": it.get("as2") or "?",
                "읍면동": it.get("as3") or "",
                "bjdCode": it.get("bjdCode"),
            }
        total = int(body.get("totalCount") or 0)
        print(f"  단지목록 p{page}: {len(items)}건 (누적 {len(out):,}/{total:,})")
        if not items or len(out) >= total:
            break
        page += 1
    CACHE.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"■ 전국 등록 단지 {len(out):,}곳 캐시 저장")
    return out
