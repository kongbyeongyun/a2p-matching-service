"""설정 및 상수 — 투찰업체 분류 파이프라인.

분야 키워드 사전은 fields.py 로 분리 (실데이터 빈도 분석 기반이라 자주 손댄다).
"""
import os
import re
from pathlib import Path

# ══════════ 설정 ══════════
# 배포 시 환경변수 KAPT_KEY 로 주입한다. 없으면 로컬 개발용 키를 쓴다.
MY_KEY        = (os.environ.get("KAPT_KEY")       # 공공데이터포털 인증키 — 환경변수 또는
                 or (lambda p: p.read_text().strip() if p.exists() else "")(
                     Path(__file__).resolve().parent / "kapt_key.txt"))   # 로컬 파일(저장소 제외)
ROWS_PER_PAGE = 5000        # 결과공지 목록. 5000까지 정상 응답 확인 (10000 요청해도 상한 미도달)
CALL_INTERVAL = 0.8         # 초. 이보다 짧으면 403(rate limit)이 섞인다 — 실측값
DAILY_LIMIT   = 10_000      # 개발계정 트래픽. 근접 시 자동 중단 후 캐시로 재개

# 발송로그·수신거부목록·클릭로그가 쌓이는 위치. 도커 컨테이너 안(코드와 같은 경로)에
# 두면 재배포(docker rm -f)할 때마다 통째로 날아간다(실측: 수신거부 이력 소실) —
# 배포 시 A2P_DATA_DIR을 호스트 볼륨 마운트 경로로 지정하면 컨테이너를 새로 만들어도
# 데이터가 남는다. 로컬 개발은 지정 안 해도 코드 폴더에 그대로 쌓여 기존과 동일하게 동작.
DATA_DIR = Path(os.environ.get("A2P_DATA_DIR") or Path(__file__).resolve().parent)
DATA_DIR.mkdir(parents=True, exist_ok=True)
# ═════════════════════════

# 입찰결과공지 API (15059177) — 파이프라인 기준 소스.
# 공고 API(15058166)는 진행중 공고만 보관해 과거 3년 조회 불가 (2025-07 구간에 2건만 잔존).
RES_HOST = "https://apis.data.go.kr/1613000/ApHusBidResultNoticeInfoOfferServiceV2"

# 기간 페이징이 실제로 동작하는 유일한 오퍼레이션 = 마감일 조회.
# getPblAncDeSearchV2(공고일)는 날짜 파라미터를 무시하고 전체 116만건을 그대로 준다 (실측).
RES_LIST_OP   = "getBidClosDeSearchV2"       # startDate/endDate = 입찰마감일 기준
RES_ENTRPS_OP = "getBidEntrpsInfoSearchV2"   # 참여업체: companyName · bidSuccessfulYn

# 공동주택 단지 목록 API (15058453) — 시군구 필터(용인 파일럿)용
APT_LIST_API = "https://apis.data.go.kr/1613000/AptListService3/getSigunguAptList3"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"

# K-APT 자체 지역코드 (표준 행정코드와 다름). 12 = 광주+전남 통합.
AREA = {"11":"서울","12":"전남광주","26":"부산","27":"대구","28":"인천","30":"대전",
        "31":"울산","36":"세종","41":"경기","43":"충북","44":"충남","47":"경북",
        "48":"경남","50":"제주","51":"강원","52":"전북"}

# 법정동 시군구코드 프리셋 (단지 목록 API용)
SIGUNGU_PRESET = {
    "용인": ["41461", "41463", "41465"],   # 처인구·기흥구·수지구
}

# t2 코드 → 대분류 (K-apt 전수조사 rules.py와 동일 기준)
TYPE2 = {"02": "공사", "03": "용역", "04": "물품", "05": "기타(잡수입)"}

# 결과 API의 bidState — swagger 설명(1신규/2수정/3재공고)은 공고 API 값이라 여기선 틀리다.
# 5년 원장 402,630건으로 확인한 실제 값 (amount 보유율이 낙찰 정의와 100% 일치):
#   4 → 유찰 (34.2%)             amount 0%   "참가업체 미달로 인한 유찰" 등
#   5 → 낙찰 (42.7%)             amount 100% "최저가 낙찰", "적격심사…"
#   6 → 수정·재공고로 대체 (14.6%) amount 0%   "공고문 수정", "산출내역서 수정"
#   7 → 수정·재공고로 대체 (8.0%)  amount 0%   "수정공고로 인한 취소건" — 2021~22년에 쓰던 구코드
#   9 → 낙찰 (0.5%)              amount 100%
#  10 → 낙찰 (155건)             amount 100% — 2021~22년 구코드
BID_STATE = {"4": "유찰", "5": "낙찰", "6": "수정·재공고로 대체",
             "7": "수정·재공고로 대체", "9": "낙찰", "10": "낙찰"}
WON_STATES        = {"5", "9", "10"}
SUPERSEDED_STATES = {"6", "7"}   # 같은 입찰이 다른 bidNum으로 다시 뜸 = 중복. 집계 제외


def bid_status(it) -> str:
    return BID_STATE.get(str(it.get("bidState") or ""), f"기타({it.get('bidState')})")

# ── 업체명 정규화 ────────────────────────────────────────
# (주)·㈜·주식회사·유한회사 등 법인 표기와 공백 차이를 무시하고 동일 업체로 병합
CORP_PAT = re.compile(
    r"\(\s*주\s*\)|㈜|주식회사|\(\s*유\s*\)|유한회사|\(\s*합\s*\)|합자회사|유한책임회사")
NONWORD  = re.compile(r"[\s\.\-·,]+")

# hwp/입력 텍스트에 섞이는 제어문자 — 엑셀 저장 시 IllegalCharacterError 유발
ILLEGAL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def clean_cell(v):
    return ILLEGAL.sub('', v) if isinstance(v, str) else v


def normalize_company(name: str) -> str:
    """집계용 정규화 키. 표시용 이름은 원문 중 최빈값을 쓴다."""
    if not name:
        return ""
    key = CORP_PAT.sub("", str(name))
    key = NONWORD.sub("", key)
    return key.strip().lower()
