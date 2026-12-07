"""AI(Claude Sonnet) 보조 분야 분류 — '어려운 제목'만 AI에게 묻는다.

백테스트(ai_분류_백테스트.py, 실제 투찰업체 주력분야 기준):
  일반 제목은 키워드 규칙과 AI 정확도가 같아(약 90%) 규칙을 그대로 쓰고,
  키워드가 두 분야 이상에 걸리거나 장소어·미분류로 떨어지는 '어려운 제목'만
  Sonnet에게 묻는다. 결과는 제목별로 DATA_DIR/ai_field_cache.json에 저장해
  같은 제목은 다시 묻지 않는다.

안전장치
  · 키가 없거나(DATA_DIR/anthropic_key.json · ANTHROPIC_API_KEY), SDK가 없거나,
    API 오류·시간초과면 조용히 키워드 규칙 결과를 쓴다 → 서비스가 멈추지 않는다.
  · 하루 호출 상한 AI_DAILY_MAX(기본 300).
  · 주택관리업자 코드(t1=01)는 AI 대상이 아니다(코드가 제목보다 확실).
"""
import datetime
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from classify import classify_field
from config import DATA_DIR
from fields import (FIELD_KEYWORDS, LOCATION_FALLBACK, SELL_FIELD, INCOME_FIELD,
                    UNMATCHED, SELL_KW, INCOME_KW)

MODEL = os.environ.get("AI_FIELD_MODEL", "claude-sonnet-5-5")
DAILY_MAX = int(os.environ.get("AI_DAILY_MAX") or "300")
CACHE_PATH = Path(DATA_DIR) / "ai_field_cache.json"
KEY_PATH = Path(DATA_DIR) / "anthropic_key.json"

FIELDS = ([SELL_FIELD, INCOME_FIELD] + [f for f, _, _ in FIELD_KEYWORDS]
          + [f for f, _, _ in LOCATION_FALLBACK] + [UNMATCHED])
_LOC = {f for f, _, _ in LOCATION_FALLBACK} | {UNMATCHED}


def _field_list():
    hint = {SELL_FIELD: SELL_KW, INCOME_FIELD: INCOME_KW}
    hint.update({f: kws for f, _, kws in FIELD_KEYWORDS})
    hint.update({f: kws for f, _, kws in LOCATION_FALLBACK})
    return "\n".join(f"- {f}" + (f"  (예: {', '.join(hint[f][:8])})" if hint.get(f) else "")
                     for f in FIELDS)


SYSTEM_PROMPT = (
    "너는 한국 공동주택(아파트) 입찰 공고 제목을 보고, 이 일을 실제로 수주할 업체의 "
    "업종 분야를 고르는 분류기다.\n\n"
    "판단 원칙 — '실제로 어떤 업체들이 투찰하는가'를 기준으로 고른다\n"
    "1. 제목에 나온 장소·설비 이름이 아니라 실제로 발주하는 일로 판단한다. "
    "예: '승강기 내부 모니터 광고업체' → 수입(광고), '수변전실 에어컨 설치' → 공조·냉방, "
    "'지하주차장 비상벨 설치' → CCTV·보안, '옥상 배수로 방수' → 도장·방수, "
    "'지하주차장 바닥 에폭시' → 도장·방수, '외벽 유리창 청소' → 청소·미화.\n"
    "2. 특정 공사의 설계·감리는 그 공사 분야로 본다(그 분야 업체들이 투찰한다). "
    "예: '균열보수 및 재도장공사 설계감리' → 도장·방수, '승강기 교체공사 감리' → 승강기. "
    "설계·감리(건축)는 대상 공종이 드러나지 않는 순수 설계·감리일 때만.\n"
    "3. 법정 점검도 그 설비 업체가 한다: 소방시설 점검 → 소방·방재, 기계설비 성능점검·유지관리 → "
    "기계설비·급배수, 전기설비 점검(직무고시) → 전기·수변전, 승강기 유지관리 → 승강기. "
    "안전점검·진단은 건축물·옹벽·시설물 정밀안전점검/진단, 석면·실내공기질 조사 등일 때.\n"
    "4. 저수조 청소·오수관 청소·배관 세관·관 내부 이물질/슬러지 제거·수평수직관 청소 → 기계설비·급배수. "
    "수목 소독·병충해 방제 → 조경·수목(실내소독과 함께면 소독·방역). "
    "냉난방기·시스템에어컨(교체·세척) → 공조·환기·냉방. ACB·VCB 차단기 → 전기·수변전. "
    "CCTV와 주차관제·로비폰을 같이 하는 공사 → CCTV·보안. 급수·소방 펌프 → 기계설비·급배수.\n"
    "5. 옥상 슁글·지붕 방수, 옥상 코팅, 외벽·계단 대리석 보수, 균열 보수, 하자보수 공사 → 도장·방수. "
    "옥상·지붕은 지붕재 자체의 구조 공사일 때만. 하자 진단·하자소송 대리인 → 하자진단·소송.\n"
    "6. 아스콘·아스팔트 포장과 차선도색, 단지 내 도로·진입로 정비 → 보도블럭·포장. "
    "간판·사인물·로고·채널사인·표지판·안내도 → 조명·LED. 정자·파고라 보수 → 조경·수목. "
    "주민운동시설·휘트니스 위탁운영(위탁관리) → 커뮤니티·위탁운영.\n"
    "7. 단지가 돈을 받는 매각·재활용·광고·임대는 수입 분야다.\n"
    "8. 아래 목록 중 하나만 고른다. 어느 것도 맞지 않으면 기타(미분류).\n\n"
    "분야 목록\n" + _field_list()
)

_SCHEMA = {"type": "object", "properties": {"분야": {"type": "string", "enum": FIELDS}},
           "required": ["분야"], "additionalProperties": False}


def is_hard(title, it=None):
    """키워드 규칙이 헷갈리는 제목인가 — 두 분야 이상 키워드 or 장소어·미분류 폴백."""
    if it is not None and str(it.get("codeClassifyType1") or "").zfill(2) == "01":
        return False
    rule = classify_field(title, it)
    if rule in (SELL_FIELD, INCOME_FIELD):
        return False
    if rule in _LOC:
        return True
    hay = (title or "").upper()
    return sum(1 for _, _, kws in FIELD_KEYWORDS if any(k.upper() in hay for k in kws)) >= 2


def ask(client, title, model=MODEL):
    """Claude에게 분야 하나를 받는다. 실패하면 (None, usage)."""
    r = client.messages.create(
        model=model,
        max_tokens=2000,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": _SCHEMA}},
        messages=[{"role": "user", "content": f"공고 제목: {title}"}],
    )
    if r.stop_reason != "end_turn":
        return None, r.usage
    text = next((b.text for b in r.content if b.type == "text"), "")
    f = json.loads(text).get("분야")
    return (f if f in FIELDS else None), r.usage


# ── 서비스용: 캐시·상한·폴백 ───────────────────────────────────────────
_lock = threading.Lock()
_cache = None
_client = None
_day = {"date": "", "n": 0}


def _api_key():
    try:
        return json.loads(KEY_PATH.read_text(encoding="utf-8")).get("api_key") or ""
    except (OSError, ValueError):
        return os.environ.get("ANTHROPIC_API_KEY", "")


def _get_client():
    global _client
    if _client is None:
        key = _api_key()
        if not key:
            return None
        try:
            import anthropic
        except ImportError:
            return None
        _client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=30)
    return _client


def _load_cache():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _cache = {}
    return _cache


def _save_cache():
    tmp = CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(_cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_PATH)


def _take_quota():
    today = datetime.date.today().isoformat()
    with _lock:
        if _day["date"] != today:
            _day.update(date=today, n=0)
        if _day["n"] >= DAILY_MAX:
            return False
        _day["n"] += 1
        return True


def prefetch(items):
    """[(title, it), ...] 중 어려운 제목을 병렬로 미리 물어 캐시에 채운다."""
    cache = _load_cache()
    todo = list({t for t, it in items if t and t not in cache and is_hard(t, it)})
    client = _get_client() if todo else None
    if not client:
        return 0

    def one(t):
        if not _take_quota():
            return t, None
        try:
            return t, ask(client, t)[0]
        except Exception as e:          # 네트워크·API 오류 → 규칙으로 폴백
            print(f"[ai_classify] {type(e).__name__}: {str(e)[:120]}", flush=True)
            return t, None

    got = 0
    with ThreadPoolExecutor(4) as pool:
        for t, f in pool.map(one, todo):
            if f:
                with _lock:
                    cache[t] = f
                got += 1
    if got:
        with _lock:
            _save_cache()
    return got


def field_of(title, it=None):
    """최종 분야: 어려운 제목이고 AI 결과가 캐시에 있으면 AI, 아니면 키워드 규칙."""
    rule = classify_field(title, it)
    if not title or not is_hard(title, it):
        return rule
    return _load_cache().get(title) or rule
