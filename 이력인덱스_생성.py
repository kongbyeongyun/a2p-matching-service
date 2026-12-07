"""이력 매칭 인덱스 빌더 — history_index.pkl.gz 생성.

5년 원장(cache_notices_5y.jsonl) + 참여업체(cache_participants.jsonl)에서
업체별 '투찰 제목 n-gram 프로필'을 만들어 압축 인덱스로 저장한다. 서버는 이
파일만 로드하면 되고 원장은 필요 없다(history_match.py가 소비).

정확도 검증(2026-08-03, 시간분리 백테스트·적합성 감사 4,166건):
  현행 분야키 매칭 정밀도@10 88.5% → 융합(이 인덱스 + 분야풀 β=6) 91.3%.
  충돌 제목(전체 19%)에서 83.1% → 89.9%로 개선이 집중된다.

메모리·용량을 위해 업체당 상위 PRUNE개 n-gram만 남긴다(가중치 기준). 서버
배포는 git이 아니라 데이터 볼륨으로: scp → ~/a2p-data/ (컨테이너 /app/data).

    python 이력인덱스_생성.py
"""
import gzip
import json
import math
import pickle
import re
from array import array
from collections import Counter, defaultdict
from pathlib import Path

from config import AREA, CORP_PAT, NONWORD
from classify import classify_type, classify_field

HERE = Path(__file__).parent
OUT = HERE / "history_index.pkl.gz"
PRUNE = 500        # 업체당 보존 n-gram 수 (가중치 상위)
IDF_MIN = 1.0      # 이보다 흔한 n-gram은 신호 없음 (질의 때도 동일 필터)
KEEP_TITLES = 12   # 업체당 보존할 '낙찰 공고 제목' 수 — 화면에 매칭 근거로 보여준다.
                   # 낙찰 건을 우선하고(실제 그 일을 해낸 증거), 없으면 투찰 건으로 채운다.

PAREN = re.compile(r"[()（）]")
WORD = re.compile(r"[가-힣A-Za-z0-9]+")


def group_key(name):
    """vendor_index_생성.py와 동일 — VIDX 업체키와 맞아야 조인된다."""
    if not name:
        return ""
    key = CORP_PAT.sub("", str(name))
    key = PAREN.sub("", key)
    key = NONWORD.sub("", key)
    return key.strip().lower()


def ngrams(title):
    out = Counter()
    for w in WORD.findall((title or "").upper()):
        w = re.sub(r"\d+", "", w)
        if len(w) < 2:
            continue
        for n in (2, 3):
            for i in range(len(w) - n + 1):
                out[w[i:i + n]] += 1
    return out


def main():
    part = {}
    for l in open(HERE / "cache_participants.jsonl", encoding="utf-8"):
        try:
            r = json.loads(l)
            part[r["bidNum"]] = r["items"]
        except json.JSONDecodeError:
            continue
    print(f"■ 참여업체 {len(part):,}건")

    prof = defaultdict(Counter)
    meta = defaultdict(lambda: {"지역": set(), "투찰": 0, "유형": Counter(),
                                "분야": Counter(), "낙찰제목": [], "투찰제목": []})
    df = Counter()
    ndoc = 0
    for l in open(HERE / "cache_notices_5y.jsonl", encoding="utf-8"):
        try:
            n = json.loads(l)
        except json.JSONDecodeError:
            continue
        items = part.get(str(n.get("bidNum")))
        if not items:
            continue
        title = n.get("bidTitle") or ""
        g = ngrams(title)
        if not g:
            continue
        ndoc += 1
        for k in g:
            df[k] += 1
        sido = AREA.get(str(n.get("bidArea") or "").zfill(2), "?")
        typ = classify_type(title, n)
        field = classify_field(title, n)
        for b in items:
            key = group_key(b.get("companyName"))
            if not key:
                continue
            prof[key].update(g)
            m = meta[key]
            m["지역"].add(sido)
            m["투찰"] += 1
            m["유형"][typ] += 1
            won = str(b.get("bidSuccessfulYn", "")).upper() == "Y"
            if won:
                m["분야"][field] += 1
            # 화면 근거용 제목 — 낙찰 건 우선, 부족하면 투찰 건으로 보충한다.
            bucket = m["낙찰제목"] if won else m["투찰제목"]
            if len(bucket) < KEEP_TITLES * 3:
                bucket.append(title)
    print(f"■ 공고 {ndoc:,}건 → 업체 프로필 {len(prof):,}개")

    idf = {k: math.log(ndoc / v) for k, v in df.items() if v >= 3 and math.log(ndoc / v) > IDF_MIN}

    keys = sorted(prof)
    kid = {k: i for i, k in enumerate(keys)}
    postings = defaultdict(lambda: (array("i"), array("f")))
    norm = array("f", [0.0]) * 0
    norms = []
    for k in keys:
        p = prof[k]
        weighted = [(c * idf[g], g) for g, c in p.items() if g in idf]
        weighted.sort(reverse=True)
        weighted = weighted[:PRUNE]
        norms.append(math.sqrt(sum(w * w for w, _ in weighted)) or 1.0)
        i = kid[k]
        for w, g in weighted:
            ids, ws = postings[g]
            ids.append(i)
            ws.append(w)

    def rep_titles(m):
        """근거용 대표 제목 — 낙찰 건 우선, 중복 제거, 최대 KEEP_TITLES개."""
        out, seen = [], set()
        for t in m["낙찰제목"] + m["투찰제목"]:
            t = " ".join(str(t).split())
            if t and t not in seen:
                seen.add(t)
                out.append(t)
            if len(out) >= KEEP_TITLES:
                break
        return out

    idx = {
        "keys": keys,
        "norm": array("f", norms),
        "투찰": array("i", [meta[k]["투찰"] for k in keys]),
        "지역": [sorted(meta[k]["지역"]) for k in keys],
        "유형": [dict(meta[k]["유형"]) for k in keys],
        # 화면에 '왜 이 업체가 매칭됐는지'를 보여주기 위한 근거 데이터
        "분야": [dict(meta[k]["분야"].most_common(3)) for k in keys],
        "제목": [rep_titles(meta[k]) for k in keys],
        "idf": idf,
        "postings": {g: (ids.tobytes(), ws.tobytes()) for g, (ids, ws) in postings.items()},
        "built_from": ndoc,
    }
    with gzip.open(OUT, "wb") as f:
        pickle.dump(idx, f, protocol=4)
    mb = OUT.stat().st_size / 1e6
    print(f"■ 저장: {OUT.name}  {mb:.1f}MB  (n-gram {len(idx['postings']):,}종, 업체당 ≤{PRUNE})")


if __name__ == "__main__":
    main()
