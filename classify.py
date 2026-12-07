"""분야 분류 (§5).

분류 순서
  1. 수입 트랙 (매각·재활용 / 광고·임대) — 단지가 돈을 받는 건. 지출 분야보다 먼저.
  2. 작업종류 사전 — fields.FIELD_KEYWORDS 순서 = 우선순위 (구체적 설비명 > 포괄 용역명)
  3. 위치 폴백 — 작업종류가 없을 때만 위치어로 건진다
  4. 미매칭 → 기타(미분류) 수기 검토 버킷

t1=01(주택관리업자)은 제목이 뭐라 적혔든 위탁관리로 확정한다 (코드가 제목보다 신뢰도 높음).
"""
from fields import (SELL_KW, SELL_FIELD, INCOME_KW, INCOME_FIELD,
                    FIELD_KEYWORDS, LOCATION_FALLBACK, UNMATCHED)
from config import TYPE2

WASTE_FIELD = "폐기물·수거"

import re as _re0
# '승강기'가 작업 대상이 아니라 '장소'로만 쓰인 제목 — 승강기 내부 모니터 광고,
# 승강기 기계실 에어컨·방수, 승강기 CCTV 등. 이걸 승강기로 잡으면 승강기 교체공사
# 공고에 방수·광고·에어컨 업체가 매칭된다(실측: 이런 공고 2,846건, 투찰업체 다수가
# 도장·방수 406·광고 216·냉방 65). 이런 제목은 승강기를 건너뛰고 다음 분야로 넘긴다.
_ELEV_AS_PLACE = _re0.compile(r"모니터|광고|영상|에어컨|냉방|방수|도장|도색|타일|LED|조명|"
                              r"CCTV|카메라|비상벨|캐노피|터널|옥탑|인터폰|월패드|방송|환기|휀스", _re0.I)


# ── 백테스트(2026-11, Sonnet 대조·실투찰 업체 기준)로 찾은 키워드 충돌 보정 ──
# '분야 키워드가 들어있지만 실제로 그 일을 발주하는 게 아닌' 제목을 다음 분야로 넘긴다.
# 에어컨·냉난방기는 '난방'·'수변전' 키워드보다 먼저 공조로 확정(실투찰=냉방업체).
_AIRCON = _re0.compile(r"에어컨|냉\s*[·,.]?\s*난방\s*(기|겸용|실내기)")
_SKIP = {
    # 차단기: 수변전 ACB·VCB 차단기는 전기, CCTV와 같이 나오면 CCTV 업체가 투찰
    "차단기·주차관제": _re0.compile(r"ACB|VCB|기중|배선용|누전|수변전|전기실|CCTV|씨씨티비", _re0.I),
    # 급수·부스터 펌프는 소방 펌프라도 기계설비 업체가 투찰
    "소방·방재": _re0.compile(r"급수|부스터"),
    # 오수·하수관 '세관'은 난방 세관이 아니라 배관 청소
    "난방·보일러·열": _re0.compile(r"오수|하수|오배수|배수관|맨홀|옥\.?내\.?관"),
    # 배수로·저수조 '방수'는 방수공사
    "기계설비·급배수": _re0.compile(r"방수"),
    # 외벽 유리창 '청소'는 청소업체, 아스콘·아스팔트 '차선도색'은 포장업체,
    # 하자보수 판결금·소송·법무법인은 하자진단·소송 쪽
    "도장·방수": _re0.compile(r"청소(?!.*(도장|도색|방수))|아스콘|아스팔트(?!\s*[슁싱]글)|재포장|판결|소송|법무|법률|대리인|청구"),
    # CCTV와 로비폰을 같이 바꾸면 CCTV 업체
    "정보통신·방송공청": _re0.compile(r"CCTV|씨씨티비", _re0.I),
    # '청소' 중 관(管) 청소는 배관업체
    "청소·미화": _re0.compile(r"수평\s*,?\s*수직관|관\s*청소|배관"),
    # 놀이시설 바닥재는 놀이터 업체
    "미장·타일·인테리어": _re0.compile(r"놀이터|놀이시설"),
    # 옹벽 '점검·진단'은 안전진단 업체
    "조경·수목": _re0.compile(r"점검|안전진단|정밀"),
    # 주민운동시설 '위탁운영'은 커뮤니티 운영업체
    "놀이터·운동시설": _re0.compile(r"위탁|운영\s*(업체|사업자|자)"),
}


def classify_field(title: str, it=None) -> str:
    """공고명 → 분야. it(공고 dict)를 주면 API 코드로 보정한다."""
    if it is not None and str(it.get("codeClassifyType1") or "").zfill(2) == "01":
        return "위탁관리(주택관리업자)"

    hay = (title or "").upper()

    # 1. 수입 트랙
    if any(k.upper() in hay for k in SELL_KW):
        return SELL_FIELD
    if any(k.upper() in hay for k in INCOME_KW):
        return INCOME_FIELD

    # 2. 작업종류
    if _AIRCON.search(title or ""):
        return "공조·환기·냉방"
    for field, _group, kws in FIELD_KEYWORDS:
        h = hay.replace("미화원", "") if field == "청소·미화" and "휴게" in hay else hay   # 미화원 휴게실 ≠ 청소
        if any(k.upper() in h for k in kws):
            if field == "승강기" and _ELEV_AS_PLACE.search(title or ""):
                continue
            if field in _SKIP and _SKIP[field].search(title or ""):
                continue
            return field

    # 3. 위치 폴백
    for field, _group, kws in LOCATION_FALLBACK:
        if any(k.upper() in hay for k in kws):
            return field

    return UNMATCHED


GROUP = {f: g for f, g, _ in FIELD_KEYWORDS}
GROUP.update({f: g for f, g, _ in LOCATION_FALLBACK})
GROUP.update({SELL_FIELD: "수입", INCOME_FIELD: "수입", UNMATCHED: "기타"})


def field_group(field: str) -> str:
    """분야 → 대분류 (설비/공사/용역/수입/위탁관리/기타)."""
    return GROUP.get(field, "기타")


def classify_type2(it) -> str:
    """API 등록 코드 기준 대분류. 단지 등록값이라 오등록이 있어 참고용."""
    t1 = str(it.get("codeClassifyType1") or "").zfill(2)
    if t1 == "01":
        return "위탁관리"
    t2 = str(it.get("codeClassifyType2") or "").zfill(2)
    return TYPE2.get(t2, "미분류")


# ── 유형 (공사/용역/물품/위탁관리/수입) — 공고명 기반 ──────────────
# API 코드는 단지 오등록이 잦아(전수조사에서 확인) 제목을 1차로 보고 코드는 폴백.
# 같은 분야도 유형이 갈리면 딴 업종이다: 승강기 용역(유지관리) 주기 345일 vs 공사(교체) 134일.
import re as _re
_SVC_STRONG = _re.compile(r'용역')
# 감리·유지보수·설계용역은 제목에 '공사'가 들어가도 본질이 용역이다.
# 예: "승강기 교체공사 감리업체 선정" = 감리(감독) 용역이지 승강기 설치공사가 아니다.
# 이걸 공사로 잡으면 설치업체에 잘못 발송된다 → _CON_STRONG(공사)보다 먼저 걸러야 한다.
_SVC_OVERRIDE = _re.compile(r'감리|유지\s*보수|설계\s*용역')
_CON_STRONG = _re.compile(r'공사|시공')
_GOODS      = _re.compile(r'구매|구입|납품|물품')
_SVC_WEAK   = _re.compile(r'유지관리|유지 관리|위탁|대행|점검|진단|감사|보험|운영|청소|경비|소독|방역|수거|검사')
_CON_WEAK   = _re.compile(r'교체|설치|보수|개선|도장|방수|포장|철거|증설|신설|리모델링|공사')
_MGMT       = _re.compile(r'주택관리업자\s*선정|위탁관리\s*(업체|사업자)\s*선정')


def classify_type(title: str, it=None) -> str:
    """공고명 → 유형. 제목에 신호가 없으면 API 코드로 폴백."""
    t = title or ""
    if it is not None and str(it.get("codeClassifyType1") or "").zfill(2) == "01":
        return "위탁관리"
    if _MGMT.search(t):
        return "위탁관리"
    hay = t.upper()
    if any(k.upper() in hay for k in SELL_KW) or any(k.upper() in hay for k in INCOME_KW):
        return "수입"
    if _SVC_OVERRIDE.search(t):        # 감리·유지보수·설계용역: '공사'어가 있어도 용역
        return "용역"
    if _SVC_STRONG.search(t):
        return "용역"
    if _CON_STRONG.search(t):
        return "공사"
    if _GOODS.search(t):
        return "물품"
    if _SVC_WEAK.search(t):
        return "용역"
    if _CON_WEAK.search(t):
        return "공사"
    if it is not None:
        api = classify_type2(it)
        if api != "미분류":
            return api
    return "기타"
