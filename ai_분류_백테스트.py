"""AI(Claude) 공고 분야 분류 백테스트 — 지금 규칙(키워드)과 정확도 비교.

정답 기준 = '실제로 그 공고에 투찰한 업체들의 주력 분야' 다수결(60% 이상 합의한
공고만 채점). 업체의 주력 분야는 그 업체의 다른 투찰 이력으로 계산하고, 채점 대상
공고 자신의 이력은 빼서(leave-one-out) 정답이 자기 분류를 그대로 베끼지 않게 했다.
다만 업체 이력의 분야 라벨 자체는 규칙 분류를 쓰므로 정답이 규칙 쪽에 약간 유리하다.
그래서 규칙과 AI가 갈린 공고는 따로 목록으로 뽑아 사람이 직접 확인한다.

표본(2025~2026 공고, 투찰업체 5곳 이상)
  · 어려운 공고: 제목이 두 분야 이상 키워드에 걸리거나, 장소 폴백·미분류로 떨어진 공고
  · 일반 공고  : 그 밖의 공고
AI 결과는 ai_분류_결과.jsonl에 쌓여 다시 돌려도 API를 다시 부르지 않는다.

키: 맥 키체인 'anthropic-api-a2p'(바탕화면 Claude키_등록.command) 또는 ANTHROPIC_API_KEY.

    python ai_분류_백테스트.py --hard 250 --normal 150
"""
import argparse
import json
import os
import random
import re
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anthropic

from classify import classify_field
from config import CORP_PAT, NONWORD
from fields import (FIELD_KEYWORDS, LOCATION_FALLBACK, SELL_FIELD, INCOME_FIELD,
                    UNMATCHED, SELL_KW, INCOME_KW)

HERE = Path(__file__).parent
MODEL = "claude-opus-5-5"
CACHE = None
EFFORT = True
PAREN = re.compile(r"[()（）]")

FIELDS = ([SELL_FIELD, INCOME_FIELD] + [f for f, _, _ in FIELD_KEYWORDS]
          + [f for f, _, _ in LOCATION_FALLBACK] + [UNMATCHED])


def gk(n):
    k = CORP_PAT.sub("", str(n or ""))
    return NONWORD.sub("", PAREN.sub("", k)).strip().lower()


def api_key():
    k = os.environ.get("ANTHROPIC_API_KEY")
    if k:
        return k
    return subprocess.run(["security", "find-generic-password", "-s", "anthropic-api-a2p", "-w"],
                          capture_output=True, text=True).stdout.strip()


def system_prompt():
    lines = []
    hint = {SELL_FIELD: SELL_KW, INCOME_FIELD: INCOME_KW}
    hint.update({f: kws for f, _, kws in FIELD_KEYWORDS})
    hint.update({f: kws for f, _, kws in LOCATION_FALLBACK})
    for f in FIELDS:
        ex = ", ".join(hint.get(f, [])[:8])
        lines.append(f"- {f}" + (f"  (예: {ex})" if ex else ""))
    return (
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
        "4. 저수조 청소·오수관 청소·배관 세관 → 기계설비·급배수. 수목 소독·병충해 방제 → 조경·수목. "
        "냉난방기·시스템에어컨(교체·세척) → 공조·환기·냉방. ACB·VCB 차단기 → 전기·수변전. "
        "CCTV와 주차관제를 같이 하는 공사 → CCTV·보안. 급수·소방 펌프 → 기계설비·급배수.\n"
        "5. 옥상 슁글·지붕 방수, 외벽·계단 대리석 보수, 균열 보수, 하자보수 공사 → 도장·방수. "
        "옥상·지붕은 지붕재 자체의 구조 공사일 때만. 간판·사인물·로고·채널사인 → 조명·LED.\n"
        "6. 단지가 돈을 받는 매각·재활용·광고·임대는 수입 분야다.\n"
        "7. 아래 목록 중 하나만 고른다. 어느 것도 맞지 않으면 기타(미분류).\n\n"
        "분야 목록\n" + "\n".join(lines)
    )


def ask(client, sysmsg, title):
    r = client.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=[{"type": "text", "text": sysmsg, "cache_control": {"type": "ephemeral"}}],
        output_config={
            **({"effort": "low"} if EFFORT else {}),
            "format": {"type": "json_schema", "schema": {
                "type": "object",
                "properties": {"분야": {"type": "string", "enum": FIELDS}},
                "required": ["분야"], "additionalProperties": False}},
        },
        messages=[{"role": "user", "content": f"공고 제목: {title}"}],
    )
    if r.stop_reason != "end_turn":
        return None, r.usage
    text = next((b.text for b in r.content if b.type == "text"), "")
    return json.loads(text)["분야"], r.usage


def build_sample(n_hard, n_normal, seed=7):
    part = {}
    for l in open(HERE / "cache_participants.jsonl", encoding="utf-8"):
        try:
            r = json.loads(l)
            part[r["bidNum"]] = r["items"]
        except json.JSONDecodeError:
            continue
    fd = defaultdict(Counter)
    rows = []
    for l in open(HERE / "cache_notices_5y.jsonl", encoding="utf-8"):
        try:
            n = json.loads(l)
        except json.JSONDecodeError:
            continue
        t = n.get("bidTitle") or ""
        f = classify_field(t, n)
        keys = {gk(b.get("companyName")) for b in part.get(str(n.get("bidNum")), [])} - {""}
        for k in keys:
            fd[k][f] += 1
        d = str(n.get("bidRegdate") or "")[:4]
        if d in ("2025", "2026") and len(keys) >= 5 and str(n.get("bidState")) not in ("6", "7"):
            rows.append((t, f, keys))

    def truth(f_self, keys):
        v = Counter()
        for k in keys:
            c = fd[k].copy()
            c[f_self] -= 1                      # 이 공고 자신은 빼고(leave-one-out)
            c = +c
            if sum(c.values()) >= 3:
                v[c.most_common(1)[0][0]] += 1
        if sum(v.values()) < 3:
            return None
        top, cnt = v.most_common(1)[0]
        return top if cnt / sum(v.values()) >= 0.6 else None

    loc = {f for f, _, _ in LOCATION_FALLBACK} | {UNMATCHED}
    hard, normal, seen = [], [], set()
    for t, f, keys in rows:
        if t in seen:
            continue
        seen.add(t)
        tr = truth(f, keys)
        if not tr:
            continue
        hay = t.upper()
        hits = sum(1 for _, _, kws in FIELD_KEYWORDS if any(k.upper() in hay for k in kws))
        (hard if (hits >= 2 or f in loc) else normal).append({"제목": t, "규칙": f, "정답": tr})
    rnd = random.Random(seed)
    rnd.shuffle(hard)
    rnd.shuffle(normal)
    return hard[:n_hard], normal[:n_normal]


def main():
    global MODEL, CACHE, EFFORT
    ap = argparse.ArgumentParser()
    ap.add_argument("--hard", type=int, default=250)
    ap.add_argument("--normal", type=int, default=150)
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--no-effort", action="store_true")
    ap.add_argument("--tag", default="v2", help="프롬프트 버전(바꾸면 AI 결과를 새로 받음)")
    args = ap.parse_args()
    MODEL, EFFORT = args.model, not args.no_effort
    CACHE = HERE / f"ai_분류_결과_{MODEL}_{args.tag}.jsonl"
    print(f"■ 모델: {MODEL}")

    fixed = HERE / (os.environ.get("SAMPLE") or "ai_분류_표본_고정.json")
    if fixed.exists():                       # 규칙을 고쳐도 같은 표본·같은 정답으로 비교
        d = json.load(fixed.open(encoding="utf-8"))
        hard, normal = d["hard"][:args.hard], d["normal"][:args.normal]
    else:
        hard, normal = build_sample(args.hard, args.normal)
    for x in hard + normal:                  # '규칙' = 지금 classify.py 결과
        x["규칙(이전)"], x["규칙"] = x["규칙"], classify_field(x["제목"])
    print(f"■ 표본: 어려운 공고 {len(hard)}건 · 일반 공고 {len(normal)}건")

    done = {}
    if CACHE.exists():
        for l in CACHE.open(encoding="utf-8"):
            r = json.loads(l)
            done[r["제목"]] = r["AI"]
    todo = [x for x in hard + normal if x["제목"] not in done]
    print(f"■ AI 호출 필요 {len(todo)}건 (이미 받은 {len(done)}건 재사용)")

    if todo:
        client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
        sysmsg = system_prompt()
        tok = Counter()

        def run(x):
            try:
                f, u = ask(client, sysmsg, x["제목"])
                return x["제목"], f, u
            except anthropic.APIError as e:
                print("   API 오류:", type(e).__name__, str(e)[:200], flush=True)
                return x["제목"], None, None

        with ThreadPoolExecutor(4) as pool, CACHE.open("a", encoding="utf-8") as fo:
            for i, (t, f, u) in enumerate(pool.map(run, todo), 1):
                if u:
                    tok["in"] += u.input_tokens
                    tok["cache"] += (u.cache_read_input_tokens or 0)
                    tok["out"] += u.output_tokens
                if f:
                    done[t] = f
                    fo.write(json.dumps({"제목": t, "AI": f}, ensure_ascii=False) + "\n")
                if i % 50 == 0:
                    print(f"   {i}/{len(todo)}", flush=True)
        print(f"■ 사용 토큰: 입력 {tok['in']:,} · 캐시읽기 {tok['cache']:,} · 출력 {tok['out']:,}")

    print()
    disagree = []
    for name, grp in (("어려운 공고", hard), ("일반 공고", normal), ("전체", hard + normal)):
        g = [x for x in grp if x["제목"] in done]
        if not g:
            continue
        rule0 = sum(x["규칙(이전)"] == x["정답"] for x in g) / len(g) * 100
        rule = sum(x["규칙"] == x["정답"] for x in g) / len(g) * 100
        ai = sum(done[x["제목"]] == x["정답"] for x in g) / len(g) * 100
        print(f"■ {name} {len(g)}건 — 정답(실투찰 업체 주력분야) 일치율: 이전 규칙 {rule0:.0f}% · 보강 규칙 {rule:.0f}% · AI {ai:.0f}%")
    for x in hard + normal:
        a = done.get(x["제목"])
        if a and a != x["규칙"]:
            disagree.append((x["규칙"] == x["정답"], a == x["정답"], x, a))
    print(f"\n■ 규칙과 AI가 다르게 판단한 공고 {len(disagree)}건")
    c = Counter((r, a) for r, a, _, _ in disagree)
    print(f"   AI만 맞음 {c[(False, True)]} · 규칙만 맞음 {c[(True, False)]} · 둘 다 틀림 {c[(False, False)]}")
    out = HERE / f"ai_분류_불일치_{MODEL}_{args.tag}.tsv"
    with out.open("w", encoding="utf-8") as f:
        f.write("제목\t규칙\tAI\t정답(투찰업체)\t맞춘쪽\n")
        for r, a, x, ai in disagree:
            who = "AI" if a and not r else "규칙" if r and not a else "둘다틀림"
            f.write(f"{x['제목']}\t{x['규칙']}\t{ai}\t{x['정답']}\t{who}\n")
    print(f"   상세: {out.name}")


if __name__ == "__main__":
    main()
