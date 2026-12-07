"""A2P 전체 공고 아웃리치 대시보드 — 로컬 Flask 웹앱.

    cd dashboard && python app.py   →  http://127.0.0.1:5001

구 버전(유찰구조.py 기반)은 '유찰된 공고'만 대상으로 업체 상위 8곳을 추천했다.
이 버전은 A2P에 올라온 **모든 모집중 공고**를 실시간으로 가져와, 같은
지역·분야·유형에 낙찰 이력이 있는 업체 **전원**을 매칭하고, 화면에서 바로
NCP Cloud Outbound Mailer로 이메일을 보낼 수 있게 한다.

데이터 수집·매칭 로직은 상위 폴더 공고매칭.py·vendor_data.py가 담당하고,
여기선 화면 조립과 발송 트리거만 한다.
"""
import os
import sys
import time
import datetime
from pathlib import Path

from flask import Flask, render_template, request, jsonify, redirect, session, url_for

BASE = Path(__file__).resolve().parent.parent      # 투찰업체 분류
sys.path.insert(0, str(BASE))
import vendor_data as vd                            # noqa: E402
import notice_matching as om                        # noqa: E402
import mailer                                       # noqa: E402
import send_log                                     # noqa: E402
import unsubscribe as unsub                         # noqa: E402
import click_track                                  # noqa: E402
import open_track                                   # noqa: E402
import marketing_consent as mc                       # noqa: E402
import history_match as hm                           # noqa: E402
import decision_log                                  # noqa: E402
import email_sources as es                           # noqa: E402

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or "a2p-flask-dev-secret-바꿔주세요"
app.permanent_session_lifetime = datetime.timedelta(days=30)

# 공용 비밀번호 게이트 — 업체 연락처·발송 기능이 있어 아무나 URL만 알면 들어오면 안 된다.
# 비워두면(로컬 개발 등) 게이트 자체가 꺼진다.
SITE_PASSWORD = os.environ.get("SITE_PASSWORD") or ""
# 로그인 없이 열려야 하는 경로 — 업체가 본인 이메일에서 클릭하는 링크(또는 메일
# 클라이언트가 자동으로 불러오는 오픈 추적 이미지)라 세션이 없다.
_PUBLIC_PATHS = {"/login", "/unsubscribe", "/click", "/open", "/consent", "/proceed"}


@app.before_request
def _require_login():
    if not SITE_PASSWORD or request.path in _PUBLIC_PATHS:
        return
    if not session.get("ok"):
        return redirect(url_for("login", next=request.path))

# 이메일 안의 수신거부 링크가 가리킬 주소. 로컬 테스트는 기본값 그대로 두고,
# 서버 배포 시 실제 접속 가능한 주소(예: http://<서버IP>:8080)로 반드시 넣어준다
# — 아니면 업체가 링크를 눌러도 자기 컴퓨터의 127.0.0.1로 가서 접속이 안 된다.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL") or "http://127.0.0.1:5001"
# 위에서 or 를 쓴 이유: Dockerfile이 ENV PUBLIC_BASE_URL="" 로 변수 자체는 항상
# 존재하게 해둬서, os.environ.get(key, default)의 두 번째 인자(default)는
# "키가 아예 없을 때"만 쓰이므로 절대 발동하지 않는다 — 빈 문자열도 값으로 쳐준다.

CACHE_TTL = 300     # 초. 이보다 자주 새로고침해도 K-APT·a2p.kr에 매번 새로 안 물어본다.
_cache = {"bids": None, "ts": 0}

# 발송 빈도 제한 — 같은 업체에 과도한 반복 발송(스팸 인식·KISA 신고 리스크)을 막는다.
# 환경변수로 조정 가능. 성공 발송만 카운트하며, 테스트 발송은 제한에서 제외.
SEND_DAILY_CAP = int(os.environ.get("SEND_DAILY_CAP") or "1")     # 미동의 업체 하루(자정 초기화) 최대 n회
SEND_WEEKLY_CAP = int(os.environ.get("SEND_WEEKLY_CAP") or "5")   # 미동의 업체 한 주(7일) 최대 n회

SORT_OPTIONS = {"deadline": "마감일 임박순", "latest": "최신 등록순", "repost": "재공고 우선"}


def _now_kst_key():
    """마감일시 비교용 현재시각 'YYYYMMDDHHMM'. 서버 컨테이너가 UTC로 도는 경우가
    있어(오라클 기본) 로컬시간에 기대지 않고 UTC+9로 직접 계산한다 — 공고 마감시각은
    한국시간이다."""
    now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=9)
    return now.strftime("%Y%m%d%H%M")


def _fmt_ts(iso):
    """발송로그의 ISO 시각('2026-07-28T12:56:03')을 화면용 '2026-07-28 12:56'로.
    파싱이 안 되면 원문 그대로 돌려준다(빈 값이면 빈 문자열)."""
    s = str(iso or "")
    try:
        return datetime.datetime.fromisoformat(s).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return s


def _deadline_key(마감일시):
    """'2026-08-10 12:00:00' 같은 마감시각에서 숫자만 뽑아 'YYYYMMDDHHMM'로.
    날짜만 있으면(8자리) 그 날 끝(2359)으로 봐서 당일엔 살아있게 한다."""
    d = "".join(ch for ch in str(마감일시 or "") if ch.isdigit())
    if len(d) == 8:
        d += "2359"
    return d[:12]


def drop_expired(bids):
    """마감시각이 이미 지난 공고는 목록에서 제외. 공고 API가 진행중만 준다지만
    실제로는 마감 지난 건이 남아 들어오는 경우가 있어(6월 공고가 7월 화면에 남는
    현상) 화면단에서 한 번 더 거른다. 마감시각을 못 읽으면(빈 값 등) 안전하게 남긴다."""
    now = _now_kst_key()
    out = []
    for b in bids:
        k = _deadline_key(b.get("마감일시"))
        if len(k) >= 12 and k < now:
            continue
        out.append(b)
    return out


def briefing_passed(bid):
    """현장설명회 일시가 이미 지났으면 True. '없음'이거나 일시를 못 읽으면 False(안 막음).

    현장설명회 문자열은 '2026-08-05 10:00:00 (관리사무소)'처럼 일시가 맨 앞이라,
    숫자만 뽑아 앞 12자리(YYYYMMDDHHMM)를 현재(KST)와 비교한다 — 장소에 숫자가
    섞여도 뒤쪽이라 영향 없다."""
    s = str(bid.get("현장설명회") or "")
    if not s or s == "없음":
        return False
    k = _deadline_key(s)
    if len(k) < 12:
        return False
    return k < _now_kst_key()


def sort_bids(bids, sort_key):
    if sort_key == "latest":
        # '최신순' = 공고일(날짜) 1순위, 같은 날 안에서는 a2p.kr 등록시각(초 단위) 2순위.
        # 예전엔 등록시각만으로 정렬했는데, a2p에 먼저 올라오고(등록시각) K-APT 공고일이
        # 하루 뒤인 공고가 생기면서 공고일 7/30짜리가 7/29들 사이에 끼어 보였다(화면엔
        # 공고일이 뜨므로). 공고일을 1순위로 두면 화면에 보이는 날짜 순서와 일치하고,
        # 같은 날 건은 등록시각으로 초 단위까지 최신이 위로 간다.
        return sorted(bids, key=lambda b: (b.get("공고일") or "", b.get("등록일시") or ""),
                      reverse=True)
    if sort_key == "repost":
        # 재공고·수정 공고를 앞으로, 그 안에서는 마감 임박순 — 재공고는 이전 라운드가
        # 유찰됐다는 신호라 업체 확보가 더 급하다.
        return sorted(bids, key=lambda b: (0 if b["공고구분"] in ("재공고", "수정") else 1,
                                           b["마감일시"] or "9999"))
    return sorted(bids, key=lambda b: b["마감일시"] or "9999")   # deadline (기본)


def get_open_bids(force=False):
    """모집중 A2P 공고 목록. TTL 캐시 — 홈/매칭 페이지가 매 요청마다 API를 때리지 않도록."""
    if force or _cache["bids"] is None or time.time() - _cache["ts"] > CACHE_TTL:
        _cache["bids"] = om.build_open_bids()
        _cache["ts"] = time.time()
    return _cache["bids"]


def get_cached_bids():
    """지금 캐시에 있는 그대로만 반환 — 절대 K-APT·a2p.kr을 새로 안 부른다(블로킹 없음).
    콜드 스타트(서버 막 켰을 때)면 빈 리스트."""
    return _cache["bids"] or []


def cache_is_stale():
    return _cache["bids"] is None or time.time() - _cache["ts"] > CACHE_TTL


def matches_for(bid):
    # 분야풀 후보를 이력(투찰 제목) 유사도로 재정렬·보강 — 화면·발송 로직은 그대로,
    # 리스트의 구성·순서만 정확해진다. 인덱스 없으면 rerank가 그대로 돌려준다.
    return hm.rerank(bid, vd.all_candidates(bid["지역"], bid["분야"], bid["유형"]))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        if request.form.get("password") == SITE_PASSWORD:
            session.permanent = True
            session["ok"] = True
            return redirect(request.args.get("next") or "/")
        error = "비밀번호가 틀렸습니다."
    return render_template("login.html", error=error)


@app.route("/")
def home():
    """캐시에 있는 그대로 즉시 그린다 — K-APT·a2p.kr을 기다리게 하지 않는다.
    캐시가 낡았거나 아예 없으면(콜드 스타트) 화면단 JS가 /refresh를 자동으로
    호출해 몇 초 뒤 조용히 새로고침한다(기존 수동 버튼과 같은 경로)."""
    # 메인은 '요약' 화면이라 최근 올라온 공고를 먼저 보여주는 게 자연스럽다.
    # 상세 매칭·발송을 하는 /rescue는 마감 임박순(deadline)을 기본으로 유지.
    sort_key = request.args.get("sort", "latest")
    bids = sort_bids(drop_expired(get_cached_bids()), sort_key)
    match_counts = {b["번호"]: len(matches_for(b)) for b in bids}
    kpi = {
        "공고": len(bids),
        "매칭업체합계": sum(match_counts.values()),
        # 오늘 열린 공고에 매칭된 업체가 아니라, 우리가 확보한 연락처 원장(전체) 규모를 보여준다.
        # 발송에 실제로 쓸 수 있는 이메일 = 직접 수집(출처 기록) + 광고 수신동의
        "이메일가능": es.stats()["확보"] + len(mc.all_records()),
        "전화가능": len(vd.PHONE),
    }
    by_field = {}
    for b in bids:
        by_field[b["분야"]] = by_field.get(b["분야"], 0) + 1
    # 모든 분야를 막대로 표시(오른쪽 여백이 넉넉해 전부 보여줘도 된다) — 분포 합계가
    # 전체 공고 수와 그대로 맞아떨어진다.
    by_field = sorted(by_field.items(), key=lambda x: -x[1])
    recent = bids[:12]
    # 공고(bidNum)별 발송 이력 — 목록에 '발송됨 일시' 표시(rescue와 동일).
    sent = send_log.sent_map()
    sent_at = {bn: _fmt_ts(max(mails.values())) for bn, mails in sent.items() if mails}
    sent_bids = set(sent_at)
    age = int(time.time() - _cache["ts"]) if _cache["ts"] else None
    ss = send_log.load_stats()
    cs = click_track.stats()
    # 클릭률 = 총 클릭 ÷ 총 발송(메일 1통당 클릭률). 같은 업체에 여러 번 보낸 것도
    # 각각의 발송으로 세는 '발송 건당' 기준이다.
    click_rate = round(cs["총클릭"] / ss["총발송"] * 100, 1) if ss["총발송"] else 0.0
    return render_template("home.html", kpi=kpi, bids=recent, by_field=by_field,
                           match_counts=match_counts, cache_age=age, stale=cache_is_stale(),
                           sort=sort_key, sort_options=SORT_OPTIONS,
                           sent_bids=sent_bids, sent_at=sent_at,
                           send_stats=ss, click_stats=cs, click_rate=click_rate,
                           consent_stats=mc.stats())


@app.route("/rescue")
def rescue():
    """단지별 업체 매칭. 이름은 구 버전 URL 호환을 위해 유지.

    home()과 같은 이유로 get_open_bids()(블로킹) 대신 get_cached_bids()를 쓴다 —
    이 라우트가 여전히 블로킹 버전을 쓰고 있어서, 캐시가 만료된 상태로 공고를
    이리저리 눌러볼 때마다 매번 5초 안팎의 실시간 재조회가 걸려 "버퍼링"처럼
    느껴졌다(실측 확인된 원인). 화면단 JS가 캐시 낡았을 때 자동으로 백그라운드
    새로고침을 건다(home과 동일 패턴).
    """
    # 모든 목록은 최신순을 기본값으로 통일(메인과 동일). 마감 임박순은 사용자가
    # 직접 고르면 유지된다.
    sort_key = request.args.get("sort", "latest")
    bids = sort_bids(drop_expired(get_cached_bids()), sort_key)
    # 공고(bidNum)별 {이메일: 최신발송시각} — 목록 '발송됨'·발송일시 표시와 재발송 방지용.
    sent = send_log.sent_map()
    # 목록에 붙일 공고별 마지막 발송일시(가장 최근 업체 발송 기준).
    sent_at = {bn: _fmt_ts(max(mails.values())) for bn, mails in sent.items() if mails}
    sent_bids = set(sent_at)
    sel = request.args.get("bid")
    detail = None
    if sel:
        b = next((x for x in bids if str(x["번호"]) == sel), None)
        if b:
            cands = matches_for(b)
            already = sent.get(str(b.get("bidNum") or ""), {})
            for c in cands:
                ts = already.get(c.get("이메일")) if c.get("이메일") else None
                c["발송됨"] = bool(ts)
                c["발송일시"] = _fmt_ts(ts) if ts else ""
                c["동의여부"] = bool(c.get("이메일") and mc.is_consented(c["이메일"]))
            # 화면에서 작성/수정하는 건 기본(정보성) 템플릿뿐이다. 동의 업체용
            # 광고 템플릿은 화면에 노출하지 않고 발송 시점에 서버가 공고 정보로
            # 매번 새로 만든다(운영자가 "(광고)" 표기 같은 법적 문구를 실수로
            # 못 건드리게, 그리고 그룹을 수동으로 나누지 않게).
            subj_info, body_info = om.draft_email_info(
                b["단지명"], b["공고명"], b["마감일시"], b["링크"],
                field_briefing=b.get("현장설명회", "없음"))
            subj_ad, body_ad = om.draft_email_ad(
                b["단지명"], b["공고명"], b["마감일시"], b["링크"],
                field_briefing=b.get("현장설명회", "없음"))
            동의건수 = sum(1 for c in cands if c.get("동의여부"))
            detail = {"bid": b, "cands": cands, "동의건수": 동의건수,
                      "mail_subject": subj_info, "mail_body": body_info,
                      "mail_subject_ad": subj_ad, "mail_body_ad": body_ad,
                      "mailer_ready": mailer.configured(),
                      "현장설명회지남": briefing_passed(b)}
    return render_template("rescue.html", bids=bids, detail=detail, stale=cache_is_stale(),
                           sort=sort_key, sort_options=SORT_OPTIONS,
                           sent_bids=sent_bids, sent_at=sent_at)


def _enrich_contact_stats(rows, sc):
    """업체 행에 '발송횟수'·'수신거부' 정보를 붙인다(업체DB 표시용).
    발송횟수는 이메일 기준(없으면 업체명 기준) 성공 발송 횟수."""
    for r in rows:
        email = r.get("이메일", "")
        r["발송횟수"] = sc["by_email"].get(email) or sc["by_company"].get(r.get("업체명", "")) or 0
        r["수신거부"] = bool(email and unsub.is_unsubscribed(email))
    return rows


@app.route("/match")
def match_page():
    q = request.args.get("q", "").strip()
    sido = request.args.get("sido", "")
    field = request.args.get("field", "")
    typ = request.args.get("typ", "")
    band = request.args.get("band", "")
    results, price, mode = [], None, "field"
    sc = send_log.send_counts()
    if q:
        # 업체명 검색 — 지역·분야·유형과 무관하게 업체명만으로 DB를 찾는다.
        mode = "name"
        results = _enrich_contact_stats(vd.search_by_name(q), sc)
    elif sido and field and typ:
        results = _enrich_contact_stats(vd.all_candidates(sido, field, typ)[:30], sc)
        price = vd.price_of(field, typ, band or "500~700")
    return render_template("match.html", sidos=vd.SIDOS, fields=vd.FIELDS, types=vd.TYPES,
                           bands=vd.BANDS, sel=dict(sido=sido, field=field, typ=typ, band=band),
                           results=results, price=price, q=q, mode=mode)


@app.route("/price")
def price_page():
    from collections import defaultdict
    combos = defaultdict(dict)
    for k, v in vd.PRICE.items():
        f, t, b = k.split("|")
        combos[(f, t)][b] = round(v["중앙"] / 1e8, 2)
    rows = []
    for (f, t), bmap in sorted(combos.items(), key=lambda x: (x[0][1], x[0][0])):
        rows.append({"분야": f, "유형": t, **{b: bmap.get(b) for b in vd.BANDS}})
    return render_template("price.html", rows=rows, bands=vd.BANDS)


@app.route("/consented")
def consented_list():
    """광고 수신동의 업체 목록 — '공고 바로가기'를 누르며 동의한 업체들.
    앞으로 홍보성(광고성) 메일 발송 대상 DB."""
    return render_template("consent_list.html", rows=mc.all_records(),
                           declined=mc.declined_records())


@app.route("/consented/export.csv")
def consented_export():
    """동의 업체 DB를 CSV로 내려받기 — 마케팅 발송 명단으로 바로 활용."""
    from flask import Response
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["업체명", "이메일", "동의일시", "경로공고"])
    for r in mc.all_records():
        w.writerow([r["업체명"], r["이메일"], r["동의일시"], r["경로공고"]])
    # 엑셀에서 한글이 안 깨지게 UTF-8 BOM을 붙인다.
    body = "﻿" + buf.getvalue()
    return Response(body, mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=marketing_consent.csv"})


# ── 이메일 수집 (출처 기록) ──────────────────────────────────────────────
# 자동발송 범위와 같은 기준으로 '다음 발송에 나갈 공고'의 매칭 업체 중 쓸 수 있는
# 이메일이 없는 업체를 보여준다. 사람이 네이버 검색·홈페이지에서 공개된 업무용
# 이메일을 확인해 출처 URL과 함께 저장하면 바로 발송 대상이 된다.
AUTO_HOUR = 10          # 자동발송 시각(KST, 서버 크론과 맞춤)
AUTO_START_DATE = os.environ.get("AUTO_START_DATE", "2026-11-30")   # 자동발송 시작일
COLLECT_PER_BID = 40    # 공고당 기본 표시 수(매칭 점수 순). ?all=1이면 전부


def send_window(today):
    """자동발송이 today에 보낼 공고일 범위 (시작, 끝) — 직전 평일 ~ 어제."""
    start = today - datetime.timedelta(days=1)
    while start.weekday() >= 5:
        start -= datetime.timedelta(days=1)
    return start, today - datetime.timedelta(days=1)


def next_run_date():
    """다음 자동발송 날짜(KST). 평일 10시 전이면 오늘, 아니면 다음 평일."""
    k = _now_kst_key()
    d = datetime.datetime.strptime(k[:8], "%Y%m%d").date()
    if not (d.weekday() < 5 and int(k[8:10]) < AUTO_HOUR):
        d += datetime.timedelta(days=1)
    start = datetime.date.fromisoformat(AUTO_START_DATE)
    d = max(d, start)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d


@app.route("/collect")
def collect():
    run = next_run_date()
    w0, w1 = send_window(run)
    show_all = request.args.get("all") == "1"
    bids = [b for b in drop_expired(get_cached_bids())
            if str(b.get("공고일") or "") >= w0.isoformat() and not briefing_passed(b)]
    bids.sort(key=lambda b: (str(b.get("공고일") or ""), b.get("마감일시") or ""))
    seen, groups, total_need = set(), [], 0
    for b in bids:
        rows = []
        for c in matches_for(b):
            if c.get("관련성낮음") or c.get("오래된이력") or c.get("이메일"):
                continue
            name = c["업체명"]
            if name in seen:
                continue
            rec = es.get(name)
            if rec and rec.get("상태") == "없음":
                continue
            seen.add(name)
            rows.append(c)
        total_need += len(rows)
        when = run if str(b.get("공고일")) <= w1.isoformat() else None
        groups.append({"bid": b, "rows": rows if show_all else rows[:COLLECT_PER_BID],
                       "more": max(0, len(rows) - COLLECT_PER_BID) if not show_all else 0,
                       "when": when.isoformat() if when else "그다음 발송"})
    return render_template("collect.html", page="collect", groups=groups, run=run.isoformat(),
                           w0=w0.isoformat(), w1=w1.isoformat(), total_need=total_need,
                           stats=es.stats(), types=es.SOURCE_TYPES, show_all=show_all,
                           stale=cache_is_stale())


@app.route("/collect/save", methods=["POST"])
def collect_save():
    d = request.get_json(silent=True) or {}
    if d.get("action") == "none":
        err = es.mark_none(d.get("업체명"), d.get("메모", ""))
    else:
        err = es.save_email(d.get("업체명"), d.get("이메일"), d.get("출처유형"),
                            d.get("출처URL"), d.get("메모", ""))
    if err:
        return jsonify(ok=False, error=err), 400
    return jsonify(ok=True, stats=es.stats())


@app.route("/collected")
def collected_list():
    """수집한 이메일·출처 목록 — 민원 시 출처 안내용."""
    return render_template("collected_list.html", page="collect", rows=es.all_records(),
                           stats=es.stats())


@app.route("/unsubscribed")
def unsubscribed_list():
    return render_template("unsubscribe_list.html", rows=unsub.all_records())


@app.route("/unsubscribed/remove", methods=["POST"])
def unsubscribed_remove():
    """수신거부 취소 — 실수로 눌렀거나 관리자가 다시 받게 하고 싶을 때."""
    data = request.get_json(force=True) or {}
    email = data.get("email", "")
    if not email:
        return jsonify(ok=False, error="이메일이 없습니다."), 400
    unsub.remove(email)
    return jsonify(ok=True)


@app.route("/match/unsubscribe", methods=["POST"])
def match_unsubscribe():
    """업체DB 화면에서 관리자가 직접 수신거부 등록/해제. (로그인 게이트 안에 있음)"""
    data = request.get_json(force=True) or {}
    email = (data.get("email") or "").strip()
    name = data.get("name") or ""
    if not email:
        return jsonify(ok=False, error="이메일이 없습니다."), 400
    if data.get("on"):
        unsub.add(email, name)
    else:
        unsub.remove(email)
    return jsonify(ok=True, on=bool(data.get("on")))


@app.route("/refresh", methods=["POST"])
def refresh():
    """모집중 A2P 공고를 K-APT·a2p.kr에서 다시 받아온다 (캐시 무시)."""
    try:
        bids = get_open_bids(force=True)
        return jsonify(ok=True, 공고=len(bids))
    except om.PortalUnavailable as e:
        # 공공데이터포털 지연 — 이미 사람이 읽을 안내 문구를 담고 있다(자동 재시도 후 실패).
        return jsonify(ok=False, error=str(e))
    except Exception as e:
        return jsonify(ok=False, error=str(e))


@app.route("/send-mail", methods=["POST"])
def send_mail_route():
    """선택한 업체들에게 이메일 발송.

    subject/body는 화면에서 작성한 기본(정보성) 템플릿이다. 받는 사람 중
    marketing_consent DB에 있는(수신동의 완료) 업체는 화면 값을 무시하고 서버가
    그 자리에서 광고 템플릿(notice_matching.draft_email_ad)으로 자동 교체해서
    보낸다 — 운영자가 업체를 두 그룹으로 수동으로 나누는 절차는 없다.
    body_template의 {{업체명}}은 업체별로 치환한다.
    """
    data = request.get_json(force=True) or {}
    recipients = data.get("recipients") or []   # [{업체명, 이메일}, ...]
    bid_ctx = data.get("bid") or {}              # 공고 정보(발송로그·템플릿 생성용)
    test_template = data.get("template")         # 테스트 발송 시 'info'|'ad' 중 무엇을 보낼지
    if not recipients:
        return jsonify(ok=False, error="받는 업체가 선택되지 않았습니다.")

    real_link = bid_ctx.get("링크") or "https://a2p.kr"
    bid_num = bid_ctx.get("bidNum", "")
    is_test = bool(bid_ctx.get("테스트"))   # 시연용 테스트 발송은 통계에 안 남긴다(클릭·오픈도 동일)

    # 현장설명회가 이미 지난 공고는 실제 발송을 막는다(참석 못 한 업체는 투찰 불이익이라
    # 안내가 무의미·오해 소지). NCP 설정 여부보다 먼저 판정한다. 테스트 발송(나에게)은
    # 예외로 허용. 캐시에서 공고를 찾아 서버가 직접 판정(화면 값에 의존 안 함), 못 찾으면
    # 클라이언트가 준 현장설명회로 대체.
    if not is_test:
        b = next((x for x in get_cached_bids() if str(x.get("bidNum")) == bid_num), None)
        if briefing_passed(b or {"현장설명회": bid_ctx.get("현장설명회")}):
            return jsonify(ok=False, error=(
                "이 공고는 현장설명회가 이미 종료되어 발송할 수 없습니다. "
                "참석하지 않은 업체는 투찰 시 불이익을 받을 수 있어 안내 대상에서 제외됩니다."))

    if not mailer.configured():
        return jsonify(ok=False, error=(
            "NCP 발송 계정이 설정되지 않았습니다. 서버 환경변수 NCP_ACCESS_KEY / "
            "NCP_SECRET_KEY / NCP_SENDER_ADDRESS를 설정한 뒤 다시 시도하세요."))

    # 정보성(①)·광고(②) 템플릿을 둘 다 서버에서 생성한다 — 화면 편집 불가. 운영자가
    # "(광고)" 표기 등 법적 문구·본문을 실수로 못 건드리게, 공고 정보로 매번 새로 만든다.
    _a = (bid_ctx.get("단지명", ""), bid_ctx.get("공고명", ""), bid_ctx.get("마감일시", ""), real_link)
    _kw = {"field_briefing": bid_ctx.get("현장설명회", "없음")}
    info_subject, info_body = om.draft_email_info(*_a, **_kw)
    ad_subject, ad_body = om.draft_email_ad(*_a, **_kw)

    # 사람이 시스템 추천을 뒤집은 판단만 학습용으로 남긴다(테스트 발송은 제외).
    if not is_test:
        decision_log.record(bid_ctx, data.get("제외") or [], data.get("추가") or [])

    to_send, capped = [], []
    for r in recipients:
        name = r.get("업체명", "")
        email = r.get("이메일", "")
        # 실발송은 동의 여부로 자동 분기(동의→광고, 미동의→정보성). 테스트는 화면에서
        # 고른 템플릿(info/ad)으로 보낸다.
        use_ad = (test_template == "ad") if is_test else bool(email and mc.is_consented(email))
        # 발송 빈도 제한 — '미동의(정보성)' 실발송에만 적용. 동의 업체는 옵트인이라
        # 제외, 테스트도 예외. 한도: 일 1회·주 5회.
        if not is_test and email and not use_ad and (
                send_log.count_today(email) >= SEND_DAILY_CAP        # 일: 자정 초기화
                or send_log.count_recent(email, 7) >= SEND_WEEKLY_CAP):   # 주: 롤링 7일
            capped.append({"업체명": name, "이메일": email, "발송": "건너뜀",
                           "사유": f"발송빈도 제한(미동의 업체, 일 {SEND_DAILY_CAP}·주 {SEND_WEEKLY_CAP}회 초과)"})
            continue
        use_subject, use_body = (ad_subject, ad_body) if use_ad else (info_subject, info_body)
        unsub_link = unsub.link_for(email, PUBLIC_BASE_URL, company_name=name) if email else ""
        click_link = click_track.link_for(real_link, PUBLIC_BASE_URL, bid_num=bid_num,
                                          company_name=name, email=email, is_test=is_test)
        pixel = open_track.pixel_url(bid_num, PUBLIC_BASE_URL, company_name=name,
                                     email=email, is_test=is_test)
        to_send.append({
            "업체명": name, "이메일": email, "_pixel": pixel, "_advertising": use_ad,
            "_subject": use_subject.replace("{{업체명}}", name),
            "_body": (use_body.replace("{{업체명}}", name)
                     .replace("{{수신거부링크}}", unsub_link)
                     .replace("{{공고클릭링크}}", click_link)),
        })
    results = list(capped)
    for r in to_send:
        try:
            mailer.send_mail(r["이메일"], r["_subject"], r["_body"], to_name=r["업체명"],
                             open_pixel_url=r["_pixel"], advertising=r["_advertising"])
            results.append({"업체명": r["업체명"], "이메일": r["이메일"], "발송": "성공"})
            if not is_test:
                send_log.log_send(bid_ctx, r, "성공")
        except Exception as ex:
            reason = str(ex)[:150]
            results.append({"업체명": r["업체명"], "이메일": r["이메일"],
                            "발송": "실패", "사유": reason})
            if not is_test:
                send_log.log_send(bid_ctx, r, "실패", reason)
    ok_n = sum(1 for r in results if r["발송"] == "성공")
    skip_n = sum(1 for r in results if r["발송"] == "건너뜀")
    fail_n = len(results) - ok_n - skip_n
    return jsonify(ok=True, 성공=ok_n, 실패=fail_n, 건너뜀=skip_n, 결과=results)


@app.route("/click")
def click_route():
    """이메일 안 '공고 바로가기' 링크가 가리키는 공개 라우트.

    클릭을 기록한 뒤, 아직 광고 수신동의를 안 한 업체면 동의 화면을 한 번
    거치게 하고(→ /consent), 이미 동의했거나 테스트 발송이면 곧바로 a2p.kr
    공고 페이지로 302 리다이렉트한다. 동의 화면을 통해 앞으로 홍보성 메일을
    보낼 수 있는 '수신동의 업체' DB를 쌓는다.
    """
    token = request.args.get("t", "")
    url, data = click_track.resolve(token)
    if not url:
        return "잘못된 링크입니다.", 400
    if not data.get("테스트"):
        click_track.log_click(data)
    # 테스트 발송이거나 이미 동의한 업체는 게이트 없이 통과.
    if data.get("테스트") or mc.is_consented(data.get("이메일", "")):
        return render_template("splash.html", dest=url)
    return render_template("consent.html", token=token,
                           company=data.get("업체명", ""), dest=url)


@app.route("/consent", methods=["POST"])
def consent_route():
    """광고 수신동의 화면에서 '동의하고 공고 보기'를 눌렀을 때.

    토큰(t)을 다시 복호화해 누구인지·목적지 URL을 알아낸다(폼 값을 믿지 않고
    토큰을 신뢰원으로 삼는다). 동의를 기록한 뒤 공고 페이지로 리다이렉트한다.
    동의 체크가 안 됐으면 화면을 다시 보여준다.
    """
    token = request.form.get("t", "")
    url, data = click_track.resolve(token)
    if not url:
        return "잘못된 링크입니다.", 400
    # 광고 수신동의는 '선택'이다. 체크했을 때만 기록하고, 안 했어도 공고로 넘어간다
    # (동의 거부해도 서비스 이용에 불이익 없음 — 정보통신망법 제50조·개인정보보호법 제22조).
    if request.form.get("agree") == "on" and not data.get("테스트"):
        mc.add(data.get("이메일", ""), data.get("업체명", ""), data.get("bidNum", ""))
    return redirect(url, code=302)


@app.route("/proceed")
def proceed_route():
    """'동의 없이 공고 보기' 링크. 동의는 안 했지만 공고를 본 업체를 기록하고
    공고 페이지로 넘긴다(동의 vs 미동의 열람을 나눠 보기 위함)."""
    url, data = click_track.resolve(request.args.get("t", ""))
    if not url:
        return "잘못된 링크입니다.", 400
    if not data.get("테스트"):
        mc.log_declined(data.get("이메일", ""), data.get("업체명", ""), data.get("bidNum", ""))
    return redirect(url, code=302)


@app.route("/open")
def open_route():
    """메일 안 투명 픽셀이 가리키는 공개 라우트 — 열람(오픈) 추적.

    메일 클라이언트가 이 이미지를 불러오면(=메일을 열면) 기록하고 1x1 GIF를
    돌려준다. 로그인 게이트·화면단 로직과 무관하게 항상 이미지 자체는 내려준다
    (토큰이 잘못됐다고 깨진 이미지를 보여주면 이상해 보이니 그래도 픽셀은 준다).
    """
    from flask import Response
    data = open_track.resolve(request.args.get("t", ""))
    if data and not data.get("테스트"):
        open_track.log_open(data)
    return Response(open_track.PIXEL_GIF, mimetype="image/gif")


@app.route("/unsubscribe")
def unsubscribe_route():
    """이메일 안 수신거부 링크가 가리키는 공개 라우트. 업체는 로그인 없이 여기로 온다.

    토큰(t) 하나만 받는다 — 이메일은 암호화돼 토큰 안에 있어 URL에 평문으로 안 남는다.
    """
    email, company = unsub.decode_token(request.args.get("t", ""))
    ok = bool(email)
    if ok:
        unsub.add(email, company)
    return render_template("unsubscribed.html", ok=ok, email=email or "")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5001, debug=True)
