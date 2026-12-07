"""발송 판단 로그 — 실장님이 시스템 추천을 뒤집은 기록만 모은다.

목적: 매칭 정확도를 사람의 판단으로 학습시키기 위한 정답 라벨 수집.
화면은 이미 각 업체에 '왜 매칭됐는지'(주력 분야 + 유사 낙찰 이력)를 보여주므로,
실장님은 근거를 보고 체크/해제를 조정한다. 그 조정이 곧 라벨이다.

수집하는 두 신호(둘 다 '사람이 시스템과 다르게 판단한' 경우만):
  · 제외  = 시스템이 기본 선택했는데 사람이 체크를 풀었다  → 이 업체는 이런 공고에
            보내면 안 된다 (강한 부정 라벨)
  · 추가  = 시스템이 '관련성 낮음' 등으로 빼놨는데 사람이 직접 체크했다 → 필터가
            과했다 (강한 긍정 라벨)
기본값 그대로 보낸 건은 정보량이 없어 남기지 않는다(로그가 발송량만큼 불어난다).

주간 리뷰(학습)에서 이 로그를 (분야, 업체) 단위로 집계해 반복 제외되는 조합을
차단 후보로, 반복 추가되는 조합을 임계값 완화 근거로 쓴다.
"""
import json
import datetime
from pathlib import Path

from config import DATA_DIR

LOG_PATH = Path(DATA_DIR) / "decision_log.jsonl"


def record(bid_ctx, excluded, added):
    """한 번의 발송에서 나온 사람의 판단을 남긴다.

    excluded/added: [{업체명, 이메일, 유사도, 분야낙찰}] — 화면이 보내준다.
    """
    if not excluded and not added:
        return
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    base = {
        "ts": now,
        "bidNum": str(bid_ctx.get("bidNum") or ""),
        "공고명": bid_ctx.get("공고명", ""),
        "단지명": bid_ctx.get("단지명", ""),
        "지역": bid_ctx.get("지역", ""),
        "분야": bid_ctx.get("분야", ""),
        "유형": bid_ctx.get("유형", ""),
    }
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            for kind, rows in (("제외", excluded), ("추가", added)):
                for r in rows or []:
                    rec = dict(base)
                    rec.update({
                        "판단": kind,
                        "업체명": r.get("업체명", ""),
                        "이메일": r.get("이메일", ""),
                        "유사도": r.get("유사도"),
                        "분야낙찰": r.get("분야낙찰"),
                        # 판단 당시 화면에 보였던 근거 — 이게 있어야 나중에 로그만으로
                        # '왜 뺐는지'를 분석할 수 있다(사후 조인은 인덱스가 바뀌면 어긋난다).
                        "주력분야": r.get("주력분야", ""),
                        "근거공고": r.get("근거공고", ""),
                        "화면표시": r.get("화면표시", ""),
                    })
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:                 # 로그 실패가 발송을 막으면 안 된다
        print(f"[decision_log] 기록 실패: {e}")


def load(days=None):
    """최근 days일(없으면 전체) 판단 기록."""
    if not LOG_PATH.exists():
        return []
    cutoff = ""
    if days:
        cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(sep=" ", timespec="seconds")
    out = []
    for line in LOG_PATH.open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if cutoff and str(r.get("ts", "")) < cutoff:
            continue
        out.append(r)
    return out
