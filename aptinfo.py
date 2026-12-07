"""단지 기본정보 수집 — A·B 공용 캐시.

기본정보 API(15058453 AptBasisInfoServiceV4)는 kaptCode 1건씩만 조회된다.
단지 수만큼 호출해야 하므로(약 22,000곳 = 개발계정 2.2일) jsonl 캐시로 중단/재개한다.
단지 정보는 거의 안 변하니 한 번 받아두면 영구히 쓴다.

쓰는 곳:
  - 투찰업체 데이터: 지역(시군구) 매핑
  - 공고문 예측: R2 준공(kaptUsedate) · R3 규모(kaptdaCnt) · 전화/팩스(kaptTel/kaptFax)
"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from collect import _get, QuotaExceeded, ApiForbidden
from config import MY_KEY

# 이 API는 rate limit이 없고(실측 40/40 성공, 403 0건) 응답만 느리다(중앙값 1.4초).
# 그래서 대기가 아니라 병렬로 푼다. 2만건 기준 12시간 → 1시간.
WORKERS = 10

# V4는 2026-08 확인 시점에 폐기됐다("해당 오픈API 서비스가 없거나 폐기됨") → V5로 교체.
# V5 응답에는 사업주체(kaptAcompany)·분양형태(codeSaleNm)가 있어 LH/임대 단지를
# 단지명 추측 없이 정확히 가려낼 수 있다(lh_판별_수집.py 참고).
APT_INFO_API = "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusBassInfoV5"
CACHE = Path(__file__).parent / "cache_apts.jsonl"

# 쓰는 필드만 남긴다 (응답은 32개 필드)
# hoCnt(호수)를 반드시 같이 남긴다 — 신규 단지는 kaptdaCnt(세대수)가 0으로 오는 경우가
# 많은데 hoCnt엔 실제 값이 들어 있다(예: 과천포레하임 kaptdaCnt=0, hoCnt=846).
KEEP = ["kaptCode", "kaptName", "kaptAddr", "doroJuso", "bjdCode",
        "kaptTel", "kaptFax", "kaptdaCnt", "hoCnt", "kaptDongCnt", "kaptUsedate",
        "codeMgrNm", "codeHeatNm", "kaptTarea",
        # LH·임대 단지 판별용 (V5) — 사업주체와 분양형태.
        "kaptAcompany", "codeSaleNm"]


def load_cache():
    """{kaptCode: info}. 조회했지만 정보가 없던 단지는 {} 로 남아 재조회를 막는다."""
    out = {}
    if CACHE.exists():
        for line in CACHE.open(encoding="utf-8"):
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[r["code"]] = r["info"]
    return out


def _one(code, budget, lock):
    with lock:                      # budget.tick()이 한도를 넘기면 여기서 QuotaExceeded
        if budget:
            budget.tick()
    data = _get(APT_INFO_API,
                {"serviceKey": MY_KEY, "kaptCode": code, "type": "json"},
                budget=None, interval=0)
    item = (data.get("response", {}).get("body", {}) or {}).get("item") or {}
    if isinstance(item, list):
        item = item[0] if item else {}
    # kaptCode가 null이면 K-APT에 정보가 없는 단지 — {} 로 확정해 재조회를 막는다
    return {k: item.get(k) for k in KEEP} if item.get("kaptCode") else {}


def fetch(codes, budget=None):
    """미조회 단지만 병렬 조회해 캐시에 append. 한도 도달 시 남은 작업을 접고 반환."""
    cache = load_cache()
    todo = [c for c in codes if c not in cache]
    print(f"■ 단지 기본정보: 캐시 {len(cache):,}곳 / 신규 조회 {len(todo):,}곳 "
          f"(워커 {WORKERS})", flush=True)
    if not todo:
        return cache

    lock = threading.Lock()         # budget · 파일쓰기 보호
    done = quota = 0
    with CACHE.open("a", encoding="utf-8") as fp, \
            ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(_one, c, budget, lock): c for c in todo}
        for f in as_completed(futs):
            code = futs[f]
            try:
                info = f.result()
            except QuotaExceeded:
                quota += 1
                continue            # 한도 초과분은 조용히 건너뛴다 (내일 재개)
            except (ApiForbidden, Exception):
                continue            # 캐시에 안 남겨 다음 실행에서 재시도
            with lock:
                cache[code] = info
                fp.write(json.dumps({"code": code, "info": info}, ensure_ascii=False) + "\n")
                fp.flush()          # 수 시간짜리 작업이라 버퍼에 남기면 중단 시 날아간다
                done += 1
                if done % 500 == 0:
                    hit = sum(1 for c in cache.values() if c)
                    print(f"  {done:,}/{len(todo):,}  (정보보유 {hit:,}곳)", flush=True)
    if quota:
        print(f"  ⚠ 일일 한도로 {quota:,}곳 미조회 — 내일 같은 명령으로 재개하면 이어집니다")
    print(f"  이번 실행 {done:,}곳 수집 (캐시 누계 {len(cache):,}곳)", flush=True)
    return cache


# ── 주소 → 지역 ────────────────────────────────────────────
def sido_sigungu(info):
    """kaptAddr에서 (시도, 시군구) 추출. '경기도 용인시 기흥구' → ('경기', '용인시 기흥구').

    bjdCode 앞 5자리로도 시군구가 나오지만 코드표가 필요해 주소 문자열을 쓴다.
    """
    addr = (info or {}).get("kaptAddr") or (info or {}).get("doroJuso") or ""
    parts = addr.split()
    if len(parts) < 2:
        return "?", "?"
    sido = parts[0]
    sido = {"서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구",
            "인천광역시": "인천", "광주광역시": "광주", "대전광역시": "대전",
            "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기",
            "강원도": "강원", "강원특별자치도": "강원", "충청북도": "충북",
            "충청남도": "충남", "전라북도": "전북", "전북특별자치도": "전북",
            "전라남도": "전남", "경상북도": "경북", "경상남도": "경남",
            "제주특별자치도": "제주"}.get(sido, sido)
    # 용인시 기흥구처럼 시+구가 함께 오면 둘을 합쳐야 구 단위가 산다
    sgg = parts[1]
    if len(parts) > 2 and parts[2].endswith("구") and sgg.endswith("시"):
        sgg = f"{sgg} {parts[2]}"
    return sido, sgg
