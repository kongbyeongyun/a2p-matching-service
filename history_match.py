"""이력 기반 매칭 재정렬 — dashboard 매칭 목록의 정확도 개선 레이어.

키워드 분야 분류는 전체 공고의 19%가 두 분야 이상 키워드에 걸려(검사 순서로
아슬하게 해소) 감리·주차관제 같은 오분류가 구조적으로 반복된다. 이 모듈은
업체의 '실제 투찰 이력 제목'과 공고 제목의 유사도로 후보를 다시 줄 세운다.

융합 공식(적합성 감사 4,166건으로 검증, β·상수 바꾸면 재검증할 것):
    점수 = 제목유사도 × 유형일치도 + (분야풀 소속이면 +BETA)
  · 특수한 제목(주차관제·감리·쉬브로프)은 유사도가 주도 → 오분류 무력화
  · 상투 제목(청소용역·소독)은 분야풀이 주도 → 유사도 착시 방지
  정밀도@10: 현행 88.5% → 융합 91.3% (충돌 제목은 83.1% → 89.9%).

인덱스(history_index.pkl.gz)는 이력인덱스_생성.py 산출물. DATA_DIR(볼륨) 우선,
없으면 프로젝트 폴더(로컬 개발). 둘 다 없으면 rerank()는 입력을 그대로 돌려준다
— 인덱스 없이 배포돼도 기존 동작 그대로(안전 폴백).
"""
import gzip
import math
import pickle
import re
from array import array
from collections import Counter, defaultdict
from pathlib import Path

from config import CORP_PAT, NONWORD, DATA_DIR
import vendor_data as vd
import unsubscribe as unsub

BASE = Path(__file__).resolve().parent
BETA = 6.0          # 분야풀 소속 가산점 (적합성 감사에서 6~8 포화, 보수적으로 6)
SIM_FLOOR = 4.0     # 풀 밖 업체를 리스트에 '추가'하려면 필요한 최소 유사도
# '관련성 낮음' 판정 — 화면에서 기본 체크를 해제하고 전체선택에서도 뺀다(목록엔 남음).
# 재정렬만으로는 '전체선택' 발송을 못 막아, 공고와 무관한 업체에 메일이 나간 실사고가
# 있었다(자재 유통사가 2년 전 '방부목 오일스테인 시공(재도장)' 895만원 건을 최저가로
# 1회 낙찰 → 경기 도장·방수 공사 풀 549곳에 영구 잔류 → 도색공사 메일 발송).
#
# 절대 하한만으로는 부족했다: 그 유통사는 이력의 '재도장' 한 단어 때문에 일반 재도장
# 공고에서 sim 0.62를 받아 통과했다. 그래서 '그 공고 최고점 대비 몇 %인가'라는 상대
# 기준을 함께 쓴다 — 공고마다 점수 스케일이 달라(소방 18.4 vs 도색 7.2) 절대값 하나로는
# 못 맞춘다. 실측(2026-08-06, 이메일 보유 업체 기준):
#   · 외벽 재도장 384곳: 자재피아 0.62 = 최고점의 6.5% → 컷 0.96에 걸려 차단
#   · 정상 공고(소방 120곳 3곳·CCTV 19곳 3곳·경비 282곳 20곳)는 거의 영향 없음
#   · 20%로 올리면 도색 공고에서 310/384곳이 잘려 과했다
# 판정 대상은 '실적이 얇은 업체'로 한정한다. 유사도만으로 걸렀더니 그 지역·분야에서
# 114건·38건 낙찰한 확실한 전문업체까지 잘려나갔다(상대 컷이 이메일도 없는 최고점
# 업체 기준으로 잡히는 바람에). 실적이 쌓인 업체는 그 분야 사업자가 맞으므로 면제한다.
RELEVANT_MIN = 0.5      # 절대 하한
RELEVANT_RATIO = 0.20   # 그 공고 최고점 대비 이 비율 미만이면 '제목과 거의 무관'
# 실적 기준은 '전국 그 분야 낙찰수'로 본다. 지역별 낙찰수(VIDX)로 재면 전국 10건짜리
# 업체가 그 지역 2건이라는 이유로 걸러졌다(해야건설 실사례). 업체의 전문성은 지역이
# 아니라 분야로 판단하는 게 맞다.
WEAK_WINS = 2           # 이 이하일 때만 관련성 판정 대상 (그 이상은 검증된 전문업체)

# 유통·납품 성격 상호 — '공사' 유형 공고에서는 유사도와 무관하게 제외한다.
# 근거(5년 원장 실측): 유통성 상호 업체의 낙찰은 수입(재활용·매각) 9.6%, 잡수입
# 16.9%, 물품 4.4%인 반면 공사는 0.16%로 사실상 예외다. 자재를 납품했는데 공고
# 제목이 '시공'이라 공사 낙찰로 기록되는 경우가 있어(실사례: 자재 유통사가 '방부목
# 오일스테인 시공' 낙찰자로 등재) 이력만으로는 걸러지지 않는다.
# '마트'는 스마트·하이마트에 걸려 제외했다. 이 필터도 기본 체크 해제일 뿐이라
# 필요하면 화면에서 직접 체크할 수 있다.
DIST_WORDS = ("유통", "상사", "자재", "물산", "무역", "조달", "판매")
# 역할 분담(2026-08-03 확정): 1차 = 기존 키워드 분야 분류(리스트 멤버십 결정),
# 2차 = 이력 유사도(순서 재정렬·이상치 강등 검증만). 풀 밖 업체 추가(보강)는
# 기존 분류를 거치지 않은 업체가 리스트에 들어오는 유일한 통로라 껐다 —
# 분류가 틀린 공고는 보강으로 때우지 말고 키워드(1차)를 고치는 게 원칙.
EXTRA_MAX = 0       # 풀 밖 보강 업체 수 상한 (0 = 보강 안 함)

PAREN = re.compile(r"[()（）]")
WORD = re.compile(r"[가-힣A-Za-z0-9]+")

_IDX = None          # 지연 로드 캐시 (None=미시도, False=없음 확정)
_BYVENDOR = None     # 업체키 -> [(지역, VIDX값)] — 풀 밖 추가 업체의 표시 정보용


def _group_key(name):
    if not name:
        return ""
    key = CORP_PAT.sub("", str(name))
    key = PAREN.sub("", key)
    key = NONWORD.sub("", key)
    return key.strip().lower()


def _ngrams(title):
    out = Counter()
    for w in WORD.findall((title or "").upper()):
        w = re.sub(r"\d+", "", w)
        if len(w) < 2:
            continue
        for n in (2, 3):
            for i in range(len(w) - n + 1):
                out[w[i:i + n]] += 1
    return out


def _load():
    global _IDX, _BYVENDOR
    if _IDX is not None:
        return _IDX or None
    for p in (Path(DATA_DIR) / "history_index.pkl.gz", BASE / "history_index.pkl.gz"):
        try:
            if p.exists():
                with gzip.open(p, "rb") as f:
                    raw = pickle.load(f)
                # postings bytes → array 복원
                post = {}
                for g, (ib, wb) in raw["postings"].items():
                    ids = array("i"); ids.frombytes(ib)
                    ws = array("f"); ws.frombytes(wb)
                    post[g] = (ids, ws)
                raw["postings"] = post
                raw["_kid"] = {k: i for i, k in enumerate(raw["keys"])}
                _IDX = raw
                _BYVENDOR = defaultdict(list)
                for k, v in vd.VIDX.items():
                    vkey, sido, _f, _t = k.split("|")
                    _BYVENDOR[vkey].append((sido, v))
                print(f"[history_match] 인덱스 로드: {p} (업체 {len(raw['keys']):,})")
                return _IDX
        except Exception as e:                      # 손상 파일 등 — 매칭은 계속돼야 한다
            print(f"[history_match] 인덱스 로드 실패({p}): {e}")
    _IDX = False
    return None


def _field_wins(idx, key, field):
    """전국 기준 그 분야 낙찰 건수 (실적 판단용)."""
    i = idx["_kid"].get(key)
    return int(idx["분야"][i].get(field, 0)) if i is not None else 0


def _evidence(idx, key, qw):
    """이 업체가 왜 매칭됐는지 — 질의와 가장 겹치는 과거 낙찰 제목 + 주력 분야.

    실장님이 발송 전에 눈으로 판단할 근거다. 점수만 보여주면 판단이 안 되고,
    '이 업체가 실제로 해온 일'을 보여줘야 보낼지 말지 결정할 수 있다.
    """
    i = idx["_kid"].get(key)
    if i is None:
        return "", ""
    best, best_s = "", -1.0
    for t in idx["제목"][i]:
        g = _ngrams(t)
        s = sum(w * min(g.get(k, 0), 3) for k, w in qw.items() if k in g)
        if s > best_s:
            best, best_s = t, s
    fields = idx["분야"][i]
    label = " · ".join(f"{f} {c}건" for f, c in
                       sorted(fields.items(), key=lambda x: -x[1])[:2])
    return best, label


def _scores(idx, title, sido, typ):
    """업체키 -> 유사도×유형일치 점수 (해당 시도 이력 업체만)."""
    idf = idx["idf"]
    q = _ngrams(title)
    qw = {g: c * idf[g] for g, c in q.items() if g in idf}
    acc = defaultdict(float)
    for g, w in qw.items():
        post = idx["postings"].get(g)
        if not post:
            continue
        ids, ws = post
        for i, vw in zip(ids, ws):
            acc[i] += w * vw
    keys, norm, tuc, sidos, types = idx["keys"], idx["norm"], idx["투찰"], idx["지역"], idx["유형"]
    out = {}
    for i, s in acc.items():
        if sido not in sidos[i]:
            continue
        share = types[i].get(typ, 0) / max(1, tuc[i])
        out[keys[i]] = s / norm[i] * (0.45 + 0.55 * share)
    return out


def rerank(bid, cands):
    """매칭 후보를 융합 점수로 재정렬하고, 이력이 강한 풀 밖 업체를 보강한다.

    cands는 vd.all_candidates() 결과(전량). 반환 형식은 동일 — 화면·발송 로직은
    아무것도 몰라도 된다. 인덱스가 없으면 cands 그대로.
    """
    idx = _load()
    if not idx:
        return cands
    try:
        title = bid.get("공고명") or ""
        sido, typ = bid.get("지역") or "", bid.get("유형") or ""
        ss = _scores(idx, title, sido, typ)

        pool = {}
        for c in cands:
            pool[_group_key(c.get("업체명"))] = c

        # 풀 밖 보강: 유사도 충분(SIM_FLOOR↑)한 업체를 VIDX 표시정보와 함께 추가.
        # (분류가 어긋난 공고에서 '진짜 그 일 하는' 업체가 풀에 없을 때를 구제)
        extras = []
        for key in sorted(ss, key=ss.get, reverse=True):
            if len(extras) >= EXTRA_MAX:
                break
            if key in pool or ss[key] < SIM_FLOOR:
                continue
            ent = None
            for s2, v in _BYVENDOR.get(key, ()):
                if s2 == sido and (ent is None or v.get("낙찰", 0) > ent.get("낙찰", 0)):
                    ent = v
            if ent is None:
                continue
            b = vd.contact_of(ent["업체명"])
            email = b.get("이메일", "")
            if email and unsub.is_unsubscribed(email):
                continue
            if email and not vd.email_deliverable(email):
                b = {**b, "이메일": ""}
            extras.append({**ent, **b, "액션": "전화" if ent.get("낙찰", 0) >= 10 else "이메일",
                           "오래된이력": vd.is_stale(ent.get("최근낙찰일"))})
            pool[key] = extras[-1]

        extra_ids = {id(x) for x in extras}

        def fused(c):
            k = _group_key(c.get("업체명"))
            in_pool = id(c) not in extra_ids   # extras 외 전부 분야풀 출신 → β 가산
            return ss.get(k, 0.0) + (BETA if in_pool else 0.0)

        merged = cands + extras
        # 각 업체에 이 공고와의 유사도·관련성 판정을 붙인다 — 화면이 '관련성 낮음'을
        # 표시하고 기본 체크를 해제하는 근거(발송 자체를 막지는 않는다).
        top = max((ss.get(_group_key(c.get("업체명")), 0.0) for c in merged), default=0.0)
        cut = max(RELEVANT_MIN, top * RELEVANT_RATIO)
        q = _ngrams(title)
        qw = {g: c2 * idx["idf"][g] for g, c2 in q.items() if g in idx["idf"]}
        field = bid.get("분야") or ""
        is_con = typ == "공사"
        for c in merged:
            key = _group_key(c.get("업체명"))
            sim = ss.get(key, 0.0)
            wins = _field_wins(idx, key, field)
            nm = str(c.get("업체명") or "").replace(" ", "")
            dist = is_con and any(w in nm for w in DIST_WORDS)
            c["유사도"] = round(sim, 2)
            c["분야낙찰"] = wins
            c["관련성낮음"] = bool(dist or (wins <= WEAK_WINS and sim < cut))
            c["제외사유"] = "유통·납품 성격 업체" if dist else ""
            c["근거공고"], c["주력분야"] = _evidence(idx, key, qw)
        # 오래된 이력은 여전히 뒤로 — 점수가 높아도 연락 두절 위험은 별개 문제라
        # 기존 화면 규칙(오래된 이력 기본 체크해제·후순위)을 유지한다.
        merged.sort(key=lambda c: (bool(c.get("오래된이력")), -fused(c)))
        return merged
    except Exception as e:                      # 어떤 오류도 매칭 자체를 막으면 안 된다
        print(f"[history_match] rerank 실패: {e}")
        return cands
