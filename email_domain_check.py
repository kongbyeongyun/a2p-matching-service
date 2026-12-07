"""이메일 도메인 MX 사전검사 — 발송 전에 '죽은 도메인'을 걸러내기 위한 배치.

email_book.json의 모든 이메일에서 @뒤 도메인을 뽑아, 그 도메인이 실제로 메일을
받을 수 있는지(MX 레코드, 없으면 A 레코드 폴백 — RFC 5321) DNS로 조회한다.
결과를 domain_status.json에 저장하면, 런타임은 DNS를 매번 안 물어보고 이 파일만
읽어 죽은 도메인 이메일을 발송 대상에서 뺀다(오프라인 배치 → 런타임 무의존).

판정:
  ok      : MX 또는 A 레코드 있음 → 배달 가능
  dead    : 도메인이 아예 없음(NXDOMAIN) 또는 MX·A 둘 다 없음 → 배달 불가(확실)
  unknown : DNS 조회 자체가 실패(타임아웃 등) → 일시적일 수 있어 '제외 안 함'

주기적으로(또는 email_book 갱신 시) 다시 돌리면 된다.

    python email_domain_check.py
"""
import json
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import dns.resolver
import dns.exception

BASE = Path(__file__).resolve().parent
EB_PATH = BASE / "email_book.json"
OUT_PATH = BASE / "domain_status.json"

_resolver = dns.resolver.Resolver()
_resolver.timeout = 5
_resolver.lifetime = 5


def _q(domain, rtype):
    """레코드 있으면 True, 없으면(NoAnswer) False, 도메인 자체가 없으면 'nx', 조회불가면 'err'."""
    try:
        _resolver.resolve(domain, rtype)
        return True
    except dns.resolver.NoAnswer:
        return False
    except dns.resolver.NXDOMAIN:
        return "nx"
    except (dns.resolver.NoNameservers, dns.exception.Timeout, dns.exception.DNSException):
        return "err"


def check_domain(domain):
    """(status, reason) — status in {'ok','dead','unknown'}."""
    mx = _q(domain, "MX")
    if mx is True:
        return "ok", "mx"
    if mx == "nx":
        return "dead", "nxdomain"
    # MX가 없거나(NoAnswer) 조회실패면 A 레코드로 한 번 더 확인.
    a = _q(domain, "A")
    if a is True:
        return "ok", "a"
    if a == "nx":
        return "dead", "nxdomain"
    if mx is False and a is False:
        return "dead", "no-mx-no-a"   # 둘 다 NoAnswer = 메일 받을 수 없음
    return "unknown", "dns-error"     # 조회 자체가 안 됨(일시적일 수 있음 → 제외 안 함)


def domains_from_email_book():
    eb = json.loads(EB_PATH.read_text(encoding="utf-8"))
    counts = {}
    for v in eb.values():
        e = str(v or "").strip().lower()
        if "@" in e:
            d = e.rsplit("@", 1)[1]
            if d:
                counts[d] = counts.get(d, 0) + 1
    return counts


def main():
    dom_counts = domains_from_email_book()
    domains = list(dom_counts)
    print(f"고유 도메인 {len(domains):,}개 조회 시작…", flush=True)

    status = {}
    done = 0
    with ThreadPoolExecutor(max_workers=40) as pool:
        for dom, (st, reason) in zip(domains, pool.map(check_domain, domains)):
            status[dom] = st
            done += 1
            if done % 200 == 0:
                print(f"  …{done}/{len(domains)}", flush=True)

    OUT_PATH.write_text(json.dumps(status, ensure_ascii=False, indent=0), encoding="utf-8")

    dead = {d: dom_counts[d] for d, s in status.items() if s == "dead"}
    unknown = {d: dom_counts[d] for d, s in status.items() if s == "unknown"}
    ok_n = sum(1 for s in status.values() if s == "ok")
    dead_emails = sum(dead.values())
    unknown_emails = sum(unknown.values())
    total_emails = sum(dom_counts.values())

    print("\n=== 결과 ===")
    print(f"도메인   ok {ok_n} / dead {len(dead)} / unknown {len(unknown)}")
    print(f"이메일   전체 {total_emails} / 죽은도메인 {dead_emails} / 불확실 {unknown_emails}")
    print(f"저장: {OUT_PATH.name}")
    print("\n죽은 도메인 상위 20 (이메일 수):")
    for d, c in sorted(dead.items(), key=lambda x: -x[1])[:20]:
        print(f"  {c:4d}  {d}")
    if unknown:
        print("\n불확실(조회실패) 상위 10 — 제외 안 함:")
        for d, c in sorted(unknown.items(), key=lambda x: -x[1])[:10]:
            print(f"  {c:4d}  {d}")


if __name__ == "__main__":
    sys.exit(main())
