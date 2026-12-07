"""데이터 수집 — 결과공지 목록 · 참여업체 · 단지목록.

참여업체 조회는 공고당 1호출이라 jsonl 캐시로 중단/재개를 지원한다.
개발계정 일일 한도(10,000건) 근접 시 수집을 멈추고 다음날 이어서 실행.
"""
import json
import time
import datetime
import threading
from pathlib import Path

import requests
import urllib3

from config import (MY_KEY, RES_HOST, RES_LIST_OP, RES_ENTRPS_OP, APT_LIST_API,
                    UA, ROWS_PER_PAGE, CALL_INTERVAL, DAILY_LIMIT)

urllib3.disable_warnings()

HEADERS = {"User-Agent": UA}
PROBE_FILE = Path(__file__).parent / "probe_result.json"

# 스레드별 Session — 커넥션을 재사용한다.
# requests.get을 매번 새로 열면 장시간 대량 호출에서 소켓이 쌓여 처리량이 붕괴한다
# (실측: 12만건 작업이 18시간 만에 4,800건까지 떨어졌고, 재시작하니 460건/분으로 복귀).
_local = threading.local()


def _session():
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        ad = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=4, max_retries=0)
        s.mount("https://", ad)
        s.mount("http://", ad)
        _local.s = s
    return s


class QuotaExceeded(Exception):
    pass


class ApiForbidden(Exception):
    pass


class CallBudget:
    """일일 트래픽 카운터. 한도 근접 시 QuotaExceeded 발생."""
    def __init__(self, limit=DAILY_LIMIT, margin=200):
        self.limit, self.margin, self.used = limit, margin, 0

    def tick(self):
        self.used += 1
        if self.used >= self.limit - self.margin:
            raise QuotaExceeded(f"일일 한도 임박 (사용 {self.used}건). 내일 같은 명령으로 재개하세요.")


def _get(url, params, budget=None, tries=5, interval=None):
    """게이트웨이가 403(rate limit)·5xx를 수시로 뱉는다 — 백오프 후 재시도.

    403은 미신청일 때도 같은 코드라, 재시도를 다 쓰고도 403이면 그때 안내한다.

    interval: 호출 전 대기(초). 403이 나는 건 결과공지 목록(대용량 페이징)뿐이라
    기본정보처럼 단건 조회하는 API는 0을 줘도 403이 안 난다(실측 15/15 성공).
    전 API에 일괄로 0.8초를 주면 2만건 조회가 19시간 → 2시간짜리가 된다.
    """
    if budget:
        budget.tick()
    last = None
    iv = CALL_INTERVAL if interval is None else interval
    for i in range(tries):
        if iv:
            time.sleep(iv)
        try:
            r = _session().get(url, params=params, headers=HEADERS, timeout=60, verify=False)
        except requests.RequestException as ex:      # 타임아웃·연결끊김
            last = str(ex)[:60]
            time.sleep(2 ** i)
            continue
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                raise RuntimeError(f"JSON 아님 ({url}): {r.text[:200]}")
        last = r.status_code
        if r.status_code == 429 or "quota exceeded" in r.text.lower():
            # 429는 두 가지다: 순간 과속(버스트) 제한 / 진짜 일일 한도.
            # 실측상 대부분 버스트라 잠시 쉬면 풀린다 — 재시도를 다 쓰고도 429면
            # 그때 일일 한도로 판단한다.
            last = 429
            time.sleep(min(2 ** i * 2, 30))
            continue
        if r.status_code == 403 or r.status_code >= 500:
            time.sleep(2 ** i)
            continue
        r.raise_for_status()
    if last == 429:
        raise QuotaExceeded("429가 계속됨 — 일일 한도로 판단. 자정 리셋 후 재실행하세요.")
    raise ApiForbidden(
        f"{last} 반복 ({url.rsplit('/', 1)[-1]})\n"
        f"→ 403이면 활용신청 여부를, 5xx면 잠시 후 재실행을 확인하세요.")


def _items(data):
    body = data.get("response", {}).get("body", {})
    items = body.get("items") or []
    if isinstance(items, dict):                 # 단건이면 dict로 오는 API 습관 보정
        items = items.get("item", items)
        if isinstance(items, dict):
            items = [items]
    return items, int(body.get("totalCount") or 0)


def month_ranges(start, end):
    """YYYYMMDD 문자열 구간 → 월 단위 (start,end) 쌍. 페이지 폭주 방지용 청크."""
    s = datetime.date(int(start[:4]), int(start[4:6]), int(start[6:]))
    e = datetime.date(int(end[:4]), int(end[4:6]), int(end[6:]))
    while s <= e:
        nxt = (s.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
        yield s.strftime("%Y-%m-%d"), min(e, nxt - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        s = nxt


def fetch_paged(op, base_params, budget=None, label=""):
    out, page = [], 1
    while True:
        p = {"serviceKey": MY_KEY, "numOfRows": str(ROWS_PER_PAGE),
             "pageNo": str(page), "type": "json", **base_params}
        chunk, total = _items(_get(f"{RES_HOST}/{op}", p, budget))
        out.extend(chunk)
        if label:
            print(f"  {label} p{page}: {len(chunk)}건 (누적 {len(out)}/{total})")
        if not chunk or len(out) >= total or len(chunk) < ROWS_PER_PAGE:
            return out
        page += 1


def fetch_notices(start, end, budget=None):
    """[1] 결과공지 수집 — 입찰마감일 기준 기간 페이징.

    결과공지에 실렸다는 것 자체가 '완료된 입찰'이라 별도 상태 필터가 필요 없다.
    (bidState는 1신규/2수정/3재공고 = 공고 종류이지 진행 상태가 아님)
    """
    items = []
    for ms, me in month_ranges(start, end):
        items += fetch_paged(RES_LIST_OP, {"startDate": ms, "endDate": me},
                             budget, label=f"결과공지 {ms[:7]}")
    # 같은 bidNum이 페이지·월 경계에서 중복으로 오는 경우가 있다 (5년 수집 시 757건).
    # 공고 건수를 세는 게 목적이라 여기서 반드시 접는다.
    seen, uniq = set(), []
    for it in items:
        b = str(it.get("bidNum"))
        if b not in seen:
            seen.add(b)
            uniq.append(it)
    dup = len(items) - len(uniq)
    print(f"■ 결과공지 {len(uniq)}건" + (f" (중복 {dup}건 제거)" if dup else ""))
    return uniq


def entrps_param_name():
    """probe가 확정한 참여업체 조회 파라미터명. 기본 bidNum."""
    if PROBE_FILE.exists():
        return json.loads(PROBE_FILE.read_text()).get("entrps_param", "bidNum")
    return "bidNum"


def fetch_participants(bid_nums, cache_path, budget=None, workers=10):
    """[2] 참여업체 수집 — 공고당 1호출. jsonl 캐시로 재개 지원.

    단건 조회는 rate limit이 없고 응답만 느려(기본정보 API와 동일 게이트웨이 특성)
    병렬로 돈다. 한도 도달 시 남은 건 건너뛰고 캐시만 반환 — 다음날 재실행하면 이어짐.

    반환: {bidNum: [ {companyName, bidSuccessfulYn, ...}, ... ]}
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed

    cache_path = Path(cache_path)
    cache = {}
    if cache_path.exists():
        for line in cache_path.open(encoding="utf-8"):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            cache[rec["bidNum"]] = rec["items"]
        print(f"■ 캐시 적중 {len(cache):,}건 ({cache_path.name})")

    todo = [b for b in bid_nums if b not in cache]
    print(f"■ 참여업체 조회 대상 {len(todo):,}건 (총 {len(bid_nums):,}건, 워커 {workers})")
    if not todo:
        return cache
    pname = entrps_param_name()
    lock = threading.Lock()

    # 세션 재사용으로 2,000건/분까지 나오는데 그러면 서버 버스트 제한(429)에 걸린다.
    # 워커당 간격을 둬서 지속 가능한 속도(~500건/분)로 맞춘다.
    def one(bn):
        with lock:
            if budget:
                budget.tick()
        data = _get(f"{RES_HOST}/{RES_ENTRPS_OP}",
                    {"serviceKey": MY_KEY, "numOfRows": "999", "pageNo": "1",
                     "type": "json", pname: bn}, budget=None, interval=0.6)
        return _items(data)[0]

    # 청크로 끊어 처리한다. 12만개 future를 한 번에 띄우면 장시간 뒤 처리량이 붕괴한다(실측).
    CHUNK = 2000
    done = quota = 0
    stop = False
    t0 = time.time()
    with cache_path.open("a", encoding="utf-8") as fp:
        for i in range(0, len(todo), CHUNK):
            if stop:
                break
            batch = todo[i:i + CHUNK]
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = {ex.submit(one, bn): bn for bn in batch}
                for f in as_completed(futs):
                    bn = futs[f]
                    try:
                        items = f.result()
                    except QuotaExceeded:
                        quota += 1
                        stop = True          # 한도 도달 — 남은 청크는 시도하지 않는다
                        continue
                    except Exception:
                        continue             # 캐시에 안 남겨 다음 실행에서 재시도
                    with lock:
                        cache[bn] = items
                        fp.write(json.dumps({"bidNum": bn, "items": items},
                                            ensure_ascii=False) + "\n")
                        fp.flush()
                        done += 1
            rate = done / max(time.time() - t0, 1) * 60
            print(f"  참여업체 {done:,}/{len(todo):,}  ({rate:.0f}건/분)", flush=True)
    if quota:
        print(f"  ⚠ 일일 한도 도달 — 내일 같은 명령으로 재개하면 이어집니다")
    print(f"  이번 실행 {done:,}건 수집 (캐시 누계 {len(cache):,}건)", flush=True)
    return cache


def fetch_apt_codes(sigungu_codes, budget=None):
    """[선택] 시군구 법정동코드 → 해당 지역 kaptCode 집합 (용인 파일럿 필터)."""
    codes = set()
    for sg in sigungu_codes:
        out, page = [], 1
        while True:
            data = _get(APT_LIST_API,
                        {"serviceKey": MY_KEY, "sigunguCode": sg,
                         "pageNo": str(page), "numOfRows": "500", "format": "json"},
                        budget)
            items, total = _items(data)
            out.extend(items)
            if not items or len(out) >= total:
                break
            page += 1
        for it in out:
            kc = it.get("kaptCode") or it.get("kapt_code")
            if kc:
                codes.add(kc)
        print(f"  단지목록 {sg}: {len(out)}단지")
    return codes
