"""모집중 A2P 공고 실시간 수집 + 전체 업체 매칭 (구 유찰구조.py의 후신).

기존 유찰구조.py는 '유찰된 공고'만 대상으로 지역·분야·유형이 맞는 업체 상위 8곳을
추천했다. 이제는 대상과 범위가 바뀐다 — A2P에 올라온 **모든 모집중 공고**에 대해,
같은 지역·분야·유형에 낙�찰 이력이 있는 업체 **전원**에게 이메일을 보낸다.

'모집중(마감 전)' 공고 목록이 필요한데, 기존 파이프라인이 쓰는 결과공지
API(15059177)는 정의상 이미 마감된 입찰만 준다(README 참고 — 결과공지에
실렸다는 것 자체가 완료를 뜻한다). 그래서 여기서는 공고 API
(ApHusBidPblAncInfoOfferServiceV2, 15058166)를 새로 쓴다. 이 API는 진행중인
공고만 보관하므로(D 실측: 과거 구간엔 거의 안 남아 있음) 여기 걸리는 것 자체가
'아직 모집중'이라는 뜻이다. bidContent에 a2p.kr 링크가 실린 것만 걸러 우리 회사
공고로 좁히고, a2p.kr 자체 API(/api/bids/{id})로 세대수·마감시각을 보강한다.
(K-apt 전수조사/a2p.py 에 있던 것과 같은 판별 방식.)

세대수는 업체를 거르는 필터로 쓰지 않는다 — vendor_data.py 상단 주석 참고
(업체는 세대 규모로 전문화돼 있지 않다는 게 실측으로 확인됨). 시세 비교용
참고정보로만 화면에 띄운다.

    python notice_matching.py          # 오늘 기준 모집중 A2P 공고 + 매칭업체 수 콘솔 출력

파일명은 일부러 영문으로 뒀다 — 배포 번들(tar.gz)이 macOS에서 만들어져 리눅스
서버로 옮겨지는데, 한글 파일명은 tar 압축 과정에서 유니코드 정규화가
깨질 수 있다(NFC로 저장된 이름이 tar 내부에 NFD로 들어가는 게 실측 확인됨).
그러면 리눅스에서 압축을 풀었을 때 `import 공고매칭`이 파일을 못 찾아 실패한다.
로컬 전용 스크립트(예: 장기수선.py, 단지목록_5년.py)는 이 배포 경로를 타지
않아 한글 파일명이어도 안전하다.
"""
import datetime
from concurrent.futures import ThreadPoolExecutor
import time

import requests
import urllib3

from config import MY_KEY, AREA, UA
from classify import classify_field, classify_type
import vendor_data as vd

# 어려운 제목만 Claude Sonnet으로 분야 보정(ai_classify.py). 키·SDK가 없거나 API가
# 실패하면 키워드 규칙(classify_field) 그대로 — 서비스는 멈추지 않는다.
try:
    import ai_classify
except Exception as _e:                      # noqa: BLE001
    ai_classify = None
    print(f"[notice_matching] ai_classify 비활성: {_e}", flush=True)


def _field(title, it):
    if ai_classify is None:
        return classify_field(title, it)
    try:
        return ai_classify.field_of(title, it)
    except Exception:                        # noqa: BLE001
        return classify_field(title, it)

urllib3.disable_warnings()

# 2026-08 확인: V2가 폐기됐다("해당 오픈API 서비스가 없거나 폐기됨"). V3로 교체.
# V2와 필드가 같고 bidRegdate만 bidRegDate로 바뀌었는데, 아래 build_open_bids는
# 이미 bidRegDate를 읽고 있어 그대로 호환된다.
PBLANC_HOST = "https://apis.data.go.kr/1613000/ApHusBidPblAncInfoOfferServiceV3/getPblAncDeSearchV3"
A2P_DETAIL_API = "https://a2p.kr/api/bids/"
ALIVE = {"1", "2", "3"}   # 공고 API의 bidState: 1신규 2수정 3재공고 (=아직 마감 전). 결과 API와 다른 코드체계.
STATE_LABEL = {"1": "신규", "2": "수정", "3": "재공고"}

HEADERS = {"User-Agent": UA}


class PortalUnavailable(Exception):
    """공공데이터포털(data.go.kr)이 재시도 후에도 응답하지 않을 때 올린다.
    화면에 그대로 보여줄 수 있는 안내 문구를 메시지로 담는다."""


def _get_json(url, params, *, timeout=25, retries=2, backoff=1):
    """공공데이터포털은 수시로 응답이 지연(read timeout)되거나 HTML 에러페이지를 뱉는다.
    타임아웃·연결오류·JSON 파싱 실패는 잠깐 쉬었다가 다시 시도하고,
    마지막 시도까지 실패하면 사람이 읽을 안내 문구로 PortalUnavailable을 올린다.
    포털 과부하는 몇 초~몇 분이면 풀리므로 조용히 재시도하는 편이 실무에 낫다.
    실장님들이 대기하는 화면이라 최악의 경우도 ~51초(25s+1s+25s)로 묶는다."""
    last = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout, verify=False)
            data = r.json()
            # 포털은 API가 폐기·중단돼도 200/400에 '정상 JSON'인 에러 봉투를 준다.
            # 그대로 두면 body가 비어 '모집중 공고 0건'으로 조용히 넘어가 서비스가
            # 죽은 줄도 모른다(2026-08 V2 폐기 때 실제로 발생). 여기서 즉시 드러낸다.
            if "response" not in data:
                msg = ((data.get("OpenAPI_ServiceResponse") or {})
                       .get("cmmMsgHeader", {}).get("returnAuthMsg") or str(data)[:80])
                raise PortalUnavailable(
                    f"공공데이터포털 API가 정상 응답하지 않습니다: {msg}. "
                    "API 주소·버전이 바뀌었을 수 있어 확인이 필요합니다.")
            return data
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
                ValueError) as e:            # ValueError = 포털이 JSON 대신 HTML 에러페이지 반환
            last = e
            if attempt < retries:
                time.sleep(backoff * attempt)
    raise PortalUnavailable(
        "공공데이터포털(data.go.kr) 응답이 지연되고 있습니다. "
        "포털 쪽 일시적 과부하로, 잠시 후 다시 시도해주세요. "
        f"(자동 {retries}회 재시도했으나 실패)"
    ) from last


def is_a2p(it):
    return "a2p.kr" in str(it.get("bidContent") or "") or str(it.get("codeAuth")) == "10"


def _bid_id(it):
    return str(it.get("bidContent") or "").rstrip("/").rsplit("/", 1)[-1]


def fetch_open_a2p_notices(days_back=60):
    """최근 days_back일 내 공고된 것 중 아직 마감 전인 A2P 공고 원본 리스트.

    공고 API는 진행중 공고만 보관해 이미 마감된 건 자연히 빠진다(README 실측).
    방어적으로 ALIVE 상태만 한 번 더 거른다.
    """
    today = datetime.date.today()
    start = (today - datetime.timedelta(days=days_back)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")

    out, page = [], 1
    while True:
        p = {"serviceKey": MY_KEY, "startDate": start, "endDate": end,
             "numOfRows": "500", "pageNo": str(page), "type": "json"}
        body = _get_json(PBLANC_HOST, p).get("response", {}).get("body", {})
        chunk = body.get("items") or []
        if isinstance(chunk, dict):
            chunk = [chunk]
        out.extend(chunk)
        total = int(body.get("totalCount") or 0)
        if not chunk or len(out) >= total or page > 50:
            break
        page += 1

    seen, uniq = set(), []
    for it in out:
        bn = str(it.get("bidNum"))
        if bn in seen:
            continue
        seen.add(bn)
        if is_a2p(it) and str(it.get("bidState")) in ALIVE:
            uniq.append(it)
    return uniq


def enrich(it):
    """a2p.kr 자체 API로 세대수·마감시각·링크를 보강. 실패하면 정부 API 값만으로 대체."""
    try:
        r = requests.get(A2P_DETAIL_API + _bid_id(it), headers=HEADERS, timeout=15)
        d = r.json()
        data = d.get("data") if d.get("ok") else None
    except Exception:
        data = None
    if not data:
        return {"세대수": None, "마감일시": it.get("bidDeadline", ""),
                "링크": it.get("bidContent", ""), "등록일시": ""}
    apt = (data.get("author") or {}).get("apartment") or {}
    return {
        "세대수": apt.get("householdCount"),
        "마감일시": data.get("endAt") or it.get("bidDeadline", ""),
        "링크": f"https://a2p.kr/bids/{_bid_id(it)}",
        # 등록일시 = a2p.kr startAt(공고가 '실제 게시된' 시각, 초 단위). K-APT 공고일과
        # 일치한다. createdAt(단지가 '초안 작성'한 시각)은 게시보다 하루 이상 이를 수 있어
        # (초안 7/29 → 게시 7/30) 정렬이 어긋난다 — 반드시 startAt을 써야 한다.
        # startAt이 없으면 createdAt으로 폴백.
        "등록일시": str(data.get("startAt") or data.get("createdAt") or ""),
    }


def build_open_bids(days_back=60, workers=10):
    """대시보드 표준 형태로 변환.

    [{번호,공고일,단지명,지역,공고명,분야,유형,세대수,세대구간,마감일시,링크,단지코드,bidNum,공고구분,현장설명회}]

    현장설명회(bidFieldDesDate·bidFieldDesLoc)는 이미 받아오는 정부 API 응답에
    그대로 실려 있어 추가 호출이 필요 없다.

    공고구분(신규/수정/재공고)은 공고 API의 bidState를 그대로 라벨링한 것 —
    재공고는 같은 건이 마감 없이 다시 올라온 것이라 이미 연락한 업체에게
    또 보내는 걸 알아채기 쉽도록 화면에 표시한다.

    enrich()는 a2p.kr에 건당 1번 조회하는 네트워크 호출이라, 공고가 80~90건이면
    순차 처리 시 체감 지연이 크다(실측: 홈 화면 로드가 캐시 만료 직후 눈에 띄게
    느려짐). 스레드풀로 병렬 조회한다 — collect.py가 참여업체 조회에 쓰는 것과
    같은 패턴.
    """
    raws = fetch_open_a2p_notices(days_back)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        enriched = list(pool.map(enrich, raws))
    if ai_classify is not None:
        try:
            ai_classify.prefetch([(it.get("bidTitle") or "", it) for it in raws])
        except Exception as e:               # noqa: BLE001
            print(f"[notice_matching] AI 분류 건너뜀: {e}", flush=True)
    rows = []
    for i, (it, ex) in enumerate(zip(raws, enriched), 1):
        title = it.get("bidTitle") or ""
        des_date = str(it.get("bidFieldDesDate") or "").strip()
        des_loc = str(it.get("bidFieldDesLoc") or "").strip()
        if des_date:
            현장설명회 = f"{des_date} ({des_loc})" if des_loc else des_date
        else:
            현장설명회 = "없음"
        # 화면엔 날짜(공고일)만 보이고, 정렬은 a2p.kr createdAt(시각 포함)으로.
        # createdAt 없으면 공고일+자정으로 폴백해 같은 날 안에선 안정적으로 유지.
        등록일시 = ex.get("등록일시") or (str(it.get("bidRegDate") or "")[:10] + " 00:00:00")
        rows.append({
            "번호": i, "공고일": str(it.get("bidRegDate") or "")[:10],
            "등록일시": 등록일시,
            "단지명": it.get("bidKaptname", ""),
            "지역": AREA.get(str(it.get("bidArea") or "").zfill(2), "?"),
            "공고명": title,
            "분야": _field(title, it), "유형": classify_type(title, it),
            "세대수": ex.get("세대수"), "세대구간": vd.band_of(ex.get("세대수")),
            "마감일시": ex.get("마감일시"), "링크": ex.get("링크"),
            "단지코드": it.get("aptCode", ""), "bidNum": str(it.get("bidNum")),
            "공고구분": STATE_LABEL.get(str(it.get("bidState")), "?"),
            "현장설명회": 현장설명회,
        })
    rows.sort(key=lambda r: r["마감일시"] or "9999")
    return rows


def draft_email_info(apt, notice_title, deadline, link, field_briefing="없음"):
    """사전 미동의 업체용 아웃리치 초안 — 정보성 알림 (2026-07 분리 템플릿).

    자사 홍보는 1~2줄로 최소화하고 공고 정보 전달에 집중한다 — 스팸 인식을
    막고, 정보통신망법상 '광고'가 아닌 '정보성 알림'으로서의 법적 방어권을
    확보하기 위함(광고 표시·야간 발송 제한 등 광고성 정보 규제 대상이 아님).
    광고 색이 짙은 문구(혜택·프로모션 어필)는 여기 넣지 않는다 — 그건
    draft_email_ad()의 몫이다.

    {{수신거부링크}}·{{공고클릭링크}}·{{업체명}}은 업체(수신자)마다 다른 값이라
    여기서 채우지 않고 플레이스홀더로 남긴다 — 실제 값은 발송 시점에
    dashboard/app.py의 send-mail 라우트가 치환한다.
    """
    subject = f"[공고 안내] {apt} - {notice_title}"
    body = f"""안녕하세요, {{{{업체명}}}} 님.
귀사의 업종 및 영업 지역과 관련된 공동주택 입찰 공고가 신규 등록되어 정보 안내해 드립니다.

▶ 공고 명 : {notice_title}
▶ 단지 명 : {apt}
▶ 현장설명회 일정 : {field_briefing}
▶ 입찰 마감 : {deadline or '공고문 확인'}
▶ 상세 공고 확인 : [공고문 바로가기]({{{{공고클릭링크}}}})

(※ 본 메일은 공동주택 입찰 알림 서비스입니다.)

○ 본 메일은 귀사에 유용한 입찰 정보를 전달해 드리는 정보성 알림입니다.
○ 다른 목적으로 이용하거나 제3자에게 제공하지 않습니다.
○ 향후 이러한 맞춤 입찰 공고 안내 수신을 원치 않으시는 경우 아래 링크를 클릭해 주시면 즉시 발송 대상에서 제외됩니다.
[수신거부 하기]({{{{수신거부링크}}}})
"""
    return subject, body


def draft_email_ad(apt, notice_title, deadline, link, field_briefing="없음"):
    """수신동의(marketing_consent) 완료 업체용 아웃리치 초안 — 광고성 정보.

    100% 옵트인 동의를 마친 대상이라 아파트 장터의 편의 기능·혜택을 적극적으로
    어필한다. 제목 맨 앞 "(광고)" 표기는 정보통신망법 제50조 상 광고성 정보
    전송 시 의무 표시 — 임의로 빼면 안 된다. dashboard/app.py의 send-mail
    라우트는 이 템플릿으로 보낼 때 mailer.send_mail(advertising=True)를 같이
    넘겨 NCP 쪽에도 광고성으로 표시한다.
    """
    subject = f"(광고) [아파트 장터] {apt} 신규 공고 및 스마트 기능 안내"
    body = f"""안녕하세요, {{{{업체명}}}} 님!
귀사에 딱 맞는 최신 입찰 공고와 안전한 투찰을 위한 스마트 기능을 안내해 드립니다.

📌 [맞춤 입찰 공고]
▶ 공고 명 : {notice_title}
▶ 단지 명 : {apt}
▶ 현장설명회 일정 : {field_briefing}
▶ 입찰 마감 : {deadline or '공고문 확인'}
▶ 상세 공고 확인 : [공고 확인 및 사전 검수하기]({{{{공고클릭링크}}}})

🛡️ [아파트 장터]로 투찰 시 서류 결격 걱정 끝!
어려운 아파트 입찰, 서류 하나 누락되어 아깝게 탈락한 적 있으신가요?
아파트 장터의 스마트 사전 검수 기능을 활용하여 100% 안전하게 투찰해 보세요.

✔ 제출 서류 자동 매칭: 요청 서류와 제출 서류 간 일치 여부를 자동으로 확인해 누락을 방지합니다.
✔ 유효기간 사전 점검: 만료된 서류는 시스템이 자동 감지하여 오류 메시지를 띄워드립니다.
✔ 입찰 분쟁 예방 검토: 공고 내용을 미리 분석하여 분쟁 위험 요소를 짚어드립니다.
✔ 공통 서류 1초 재사용: 최초 1회 등록으로 대부분의 서류를 번거로운 반복 등록 없이 편리하게 활용하세요.

💡 {{{{업체명}}}} 전용 혜택
아파트 장터 회원님께는 맞춤 공고 알림, 다양한 혜택, 서류 자동 검수 기능 등 다양한 서비스를 제공해 드립니다.

전송자 : 민간전자입찰 플랫폼 A2P ㈜아파트 장터
문의 : 031-548-0998 | 홈페이지 : a2p.kr
○ 본 메일은 회원님의 광고성 정보 수신동의를 바탕으로 발송되었습니다.
○ 수신을 더 이상 원치 않으실 경우 언제든지 설정 해제가 가능합니다. [수신거부 하기]({{{{수신거부링크}}}})
"""
    return subject, body


if __name__ == "__main__":
    bids = build_open_bids()
    print(f"■ 모집중 A2P 공고 {len(bids)}건")
    for b in bids:
        cands = vd.all_candidates(b["지역"], b["분야"], b["유형"])
        print(f"  [{b['번호']}] {b['단지명']} · {b['지역']} · {b['분야']}/{b['유형']} "
              f"· {b['세대수']}세대 · 마감 {b['마감일시']} · 매칭업체 {len(cands)}곳")
