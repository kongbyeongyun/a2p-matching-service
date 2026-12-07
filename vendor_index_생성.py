"""vendor_index.json 재생성 — 지역×분야×유형×업체 낙찰이력 인덱스 + 최근낙찰일.

기존 vendor_index.json은 만든 스크립트가 프로젝트에 남아있지 않았다(1회성으로
돌리고 지운 것으로 추정) — 그래서 최근낙찰일 필드가 아예 없었다. 실측 확인 결과
3년 이상 낙찰 이력이 없는 (업체,지역,분야,유형) 조합이 전체의 37%(2년 이상은
55%)나 돼, 이 스크립트로 최근낙찰일을 포함해 cache_notices_5y.jsonl +
cache_participants.jsonl에서 다시 만든다.

낙찰 이력이 1건도 없는 업체는 기존과 동일하게 제외한다(매칭 공급자 풀 = 낙찰
검증된 업체만, README 원칙).

업체 묶는 키는 config.normalize_company()가 아니라 이 파일 안의 group_key()를
따로 쓴다. 실측 확인 결과 "현대엘리베이터(주)수원지사"와 "(주)현대엘리베이터(수원
지사)"처럼 지사명을 괄호 안/밖 중 어디에 썼느냐로 갈리는 표기 흔들림이 47그룹
있었다(전각괄호 （） 포함) — 같은 지사인데 낙찰이력이 쪼개져 한쪽만 '오래된
이력'으로 잘못 뜨는 원인이었다. 지사 자체는 실제로 전화·이메일이 다른 별개
사무소라 지사명까지는 지우지 않는다(본사와 지사를 합치면 지역별 매칭 정밀도가
떨어진다) — 괄호 유무 같은 순수 표기 차이만 흡수한다.

주의: phonebook.json/email_book.json은 이 group_key()가 아니라 기존
config.normalize_company()로 만들어진 파일이라(원본 빌더 스크립트가 없어
재생성 불가) 여기서 정규화를 바꾸면 연락처 조회가 깨진다. 그래서 연락처
조회(vendor_data.contact_of)는 그대로 config.normalize_company()를 쓰고,
이 group_key()는 vendor_index 안에서 업체를 묶는 용도로만 국소적으로 쓴다.

    python vendor_index_생성.py
"""
import json
import re
import statistics as st
from collections import defaultdict, Counter
from pathlib import Path

from config import CORP_PAT, NONWORD, WON_STATES, AREA
from classify import classify_field, classify_type

HERE = Path(__file__).parent

PAREN = re.compile(r"[()（）]")


def group_key(name):
    """vendor_index 그룹핑 전용 정규화. config.normalize_company + 괄호 제거.

    "(수원지사)"와 "수원지사"처럼 지사명을 괄호로 감쌌는지 여부만 다른 표기를
    같은 키로 묶는다. 지사명 자체(수원/인천 등)는 지우지 않으므로 진짜 다른
    지사는 여전히 분리된 채로 남는다.
    """
    if not name:
        return ""
    key = CORP_PAT.sub("", str(name))
    key = PAREN.sub("", key)
    key = NONWORD.sub("", key)
    return key.strip().lower()

_BAND_RANGES = [(0, 300, "~300"), (300, 500, "300~500"), (500, 700, "500~700"),
                (700, 1000, "700~1000"), (1000, 1500, "1000~1500"), (1500, 9e9, "1500~")]


def band_of(h):
    if h is None:
        return "?"
    for lo, hi, nm in _BAND_RANGES:
        if lo <= h < hi:
            return nm
    return "?"


def load_hh():
    """{aptCode: 세대수}. cache_apts.jsonl 기본정보 캐시에서 (kaptdaCnt 우선, 없으면 hoCnt)."""
    hh = {}
    for l in open(HERE / "cache_apts.jsonl", encoding="utf-8"):
        try:
            r = json.loads(l)
            i = r.get("info") or {}
        except json.JSONDecodeError:
            continue
        for k in ("kaptdaCnt", "hoCnt"):
            try:
                v = float(i.get(k))
                if v > 0:
                    hh[r["code"]] = v
                    break
            except (TypeError, ValueError):
                pass
    return hh


def main():
    reg = json.loads((HERE / "cache_aptlist.json").read_text(encoding="utf-8"))
    hh = load_hh()

    part = {}
    for l in open(HERE / "cache_participants.jsonl", encoding="utf-8"):
        try:
            r = json.loads(l)
            part[r["bidNum"]] = r["items"]
        except json.JSONDecodeError:
            continue
    print(f"■ 참여업체 캐시 {len(part):,}건 로드")

    display = defaultdict(Counter)
    stat = defaultdict(lambda: {"투찰": 0, "낙찰": 0, "금액": [], "세대밴드": Counter(), "최근낙찰일": ""})

    n_notice = n_used = 0
    for l in open(HERE / "cache_notices_5y.jsonl", encoding="utf-8"):
        try:
            n = json.loads(l)
        except json.JSONDecodeError:
            continue
        n_notice += 1
        bn = str(n.get("bidNum"))
        items = part.get(bn)
        if not items:
            continue
        title = n.get("bidTitle") or ""
        field = classify_field(title, n)
        typ = classify_type(title, n)
        code = str(n.get("aptCode") or "")
        r = reg.get(code) or {}
        sido = r.get("시도") or AREA.get(str(n.get("bidArea") or "").zfill(2), "?")
        d = str(n.get("bidDeadline") or "")[:10]
        amt = n.get("amount")
        band = band_of(hh.get(code))
        n_used += 1

        for b in items:
            name = (b.get("companyName") or "").strip()
            if not name:
                continue
            key_c = group_key(name)
            display[key_c][name] += 1
            s = stat[(key_c, sido, field, typ)]
            s["투찰"] += 1
            won = str(b.get("bidSuccessfulYn", "")).upper() == "Y"
            if won:
                s["낙찰"] += 1
                if d and d > s["최근낙찰일"]:
                    s["최근낙찰일"] = d
                if band != "?":
                    s["세대밴드"][band] += 1
                try:
                    if amt:
                        s["금액"].append(int(float(amt)))
                except (TypeError, ValueError):
                    pass

    out = {}
    for (key_c, sido, field, typ), s in stat.items():
        if s["낙찰"] == 0:
            continue
        out[f"{key_c}|{sido}|{field}|{typ}"] = {
            "업체명": display[key_c].most_common(1)[0][0],
            "투찰": s["투찰"], "낙찰": s["낙찰"],
            "낙찰률": round(s["낙찰"] / s["투찰"] * 100, 1) if s["투찰"] else 0,
            "중앙금액": int(st.median(s["금액"])) if s["금액"] else 0,
            "주력세대": s["세대밴드"].most_common(1)[0][0] if s["세대밴드"] else "?",
            "최근낙찰일": s["최근낙찰일"],
        }

    (HERE / "vendor_index.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"■ 공고 {n_notice:,}건 순회 (참여업체 보유 {n_used:,}건) / vendor_index {len(out):,}키 저장")


if __name__ == "__main__":
    main()
