"""NCP(네이버클라우드플랫폼) Cloud Outbound Mailer로 업체 아웃리치 메일 발송.

개인 네이버 웹메일 SMTP는 2단계인증 없이는 로그인이 막혀 있어(535 에러, 실측
확인) 회사 공용 계정에 쓰기 어려웠다. Cloud Outbound Mailer는 사람이 로그인하는
계정이 아니라 API 키로 인증하는 별도 서비스라 이 문제가 없다 — 발신 도메인
(a2p.kr)만 콘솔에서 인증해두면 된다.

    export NCP_ACCESS_KEY=마이페이지에서_발급받은_Access_Key
    export NCP_SECRET_KEY=마이페이지에서_발급받은_Secret_Key
    export NCP_SENDER_ADDRESS=발신자로_쓸_주소@a2p.kr

    python -c "from mailer import send_mail; send_mail('to@example.com','제목','본문')"

2026-09-17 NCP가 Cloud Outbound Mailer를 SENS(Simple & Easy Notification Service)
Mail로 이전했다. 옛 주소(mail.apigw.ntruss.com/api/v1/mails)는 이튿날부터 401로
거부돼, SENS Mail v2로 옮겼다. API 스펙은 NCP 공식 문서
(api.ncloud-docs.com/docs/en/sens-mail-request-create) 기준.
  · POST https://sens.apigw.ntruss.com/mail/v2/services/{serviceId}/requests
  · serviceId = 콘솔 SENS > Project > mail-project의 서비스 ID(NRN)
  · 성공 = 202 Accepted (접수만 확인, 실제 발송은 비동기)
"""
import os
import re
import time
import hmac
import html
import hashlib
import base64

import requests

NCP_ACCESS_KEY = os.environ.get("NCP_ACCESS_KEY", "")
NCP_SECRET_KEY = os.environ.get("NCP_SECRET_KEY", "")

# 데이터 볼륨의 키 파일이 있으면 환경변수보다 우선한다. 키를 바꿀 때 컨테이너를
# 다시 만들지 않고(=docker cp로 넣은 최신 코드를 잃지 않고) 파일만 갈아 끼우면 된다.
# 2026-10 서브 계정이 재생성되며 옛 키가 무효가 됐을 때 이 방식으로 교체했다.
try:
    import json as _json
    from config import DATA_DIR as _DATA_DIR
    _kf = _DATA_DIR / "ncp_keys.json"
    if _kf.exists():
        _k = _json.loads(_kf.read_text(encoding="utf-8"))
        NCP_ACCESS_KEY = _k.get("access_key") or NCP_ACCESS_KEY
        NCP_SECRET_KEY = _k.get("secret_key") or NCP_SECRET_KEY
except Exception as _e:                      # 키 파일이 깨져도 서비스는 떠야 한다
    print(f"[mailer] 키 파일 읽기 실패: {_e}")
SENDER_ADDRESS = os.environ.get("NCP_SENDER_ADDRESS", "")
SENDER_NAME = "아파트 장터 A2P"

# 서비스 ID는 인증 정보가 아니라 프로젝트 식별자라 기본값으로 둔다(환경변수로 덮어쓰기 가능).
MAIL_SERVICE_ID = os.environ.get("NCP_MAIL_SERVICE_ID", "ncp:mail:kr:341869777556:mail-project")
API_HOST = "https://sens.apigw.ntruss.com"
API_URI = f"/mail/v2/services/{MAIL_SERVICE_ID}/requests"


class MailerNotConfigured(Exception):
    pass


def configured():
    return bool(NCP_ACCESS_KEY and NCP_SECRET_KEY and SENDER_ADDRESS)


def _signature(method, uri, timestamp):
    """서명 = HMAC-SHA256("{메서드} {URI}\\n{타임스탬프}\\n{액세스키}", 시크릿키) 를 base64.

    (NCP API Gateway 공통 인증 방식 — 다른 NCP API에도 동일하게 쓰인다.)
    """
    msg = f"{method} {uri}\n{timestamp}\n{NCP_ACCESS_KEY}"
    sig = hmac.new(NCP_SECRET_KEY.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(sig)


# [글자](URL) 이면 글자 뒤에 링크를 숨기고, 아니면 맨 URL 자체를 링크로 — 한 정규식
# 안에서 둘 중 하나만 매칭시켜서 같은 자리가 두 번 처리(이중 <a> 래핑)되는 걸 막는다.
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)|(https?://\S+)")
_BARE_DOMAIN_RE = re.compile(r"(?<!://)\ba2p\.kr\b")   # "a2p.kr" 처럼 http(s):// 없이 쓴 경우만


def _linkify(m):
    if m.group(2):                       # [글자](URL) 매칭
        return f'<a href="{m.group(2)}">{m.group(1)}</a>'
    url = m.group(3)                     # 맨 URL 매칭
    return f'<a href="{url}">{url}</a>'


def _text_to_html(text):
    """일반 텍스트 본문(줄바꿈 문자) → 가벼운 스타일이 들어간 HTML.

    NCP Cloud Outbound Mailer의 body 필드는 HTML로 렌더링된다 — 순수 텍스트를
    그대로 보내면 줄바꿈이 공백으로 뭉개진다(실측: 네이버메일 수신 화면에서
    한 문단으로 붙어버림). 그래서 발송 직전에만 변환하고, 화면 편집창(rescue.html)
    에서는 여전히 사람이 읽기 편한 일반 텍스트를 그대로 쓴다.

    ✔ 로 시작하는 항목 줄과 "▶ 현장설명회" 줄에만 색을 입힌다(요청사항) — 나머지는
    줄바꿈만 살리고 스타일은 손대지 않는다. 구분선(─)은 색이 아니라 구조라 그대로 <hr>로 둔다.

    링크는 `[글자](URL)` 마크다운 문법을 지원한다 — 암호화된 긴 추적 링크를
    그대로 노출하지 않고 "공고문 바로가기" 같은 짧은 글자 뒤에 숨길 수 있다.
    마크다운 링크를 먼저 처리해야 그 안의 URL을 맨 URL 규칙이 또 감싸지 않는다.
    """
    out = []
    for line in text.split("\n"):
        esc = html.escape(line)
        esc = _LINK_RE.sub(_linkify, esc)
        esc = _BARE_DOMAIN_RE.sub(r'<a href="https://\g<0>">\g<0></a>', esc)
        stripped = line.strip()
        if line.startswith("✔"):
            out.append(f'<div style="margin:12px 0 2px; font-weight:700; color:#C00000">{esc}</div>')
        elif line.startswith("▶ 현장설명회"):
            # ✔ 항목과 달리 위쪽 여백을 안 준다 — 다른 "▶" 줄들과 같은 블록으로
            # 붙어 있어야 해서(요청사항), 색만 빨갛게 입히고 간격은 그대로 둔다.
            out.append(f'<div style="font-weight:700; color:#C00000">{esc}</div>')
        elif stripped and set(stripped) == {"─"}:
            out.append('<hr style="border:none; border-top:1px solid #e2e7f0; margin:18px 0">')
        elif not stripped:
            out.append('<div style="height:8px"></div>')
        else:
            out.append(f'<div>{esc}</div>')
    return ('<div style="font-family:\'Malgun Gothic\',\'Apple SD Gothic Neo\',sans-serif; '
            'font-size:14px; line-height:1.7; color:#333">' + "".join(out) + '</div>')


def _headers():
    ts = str(int(time.time() * 1000))
    return {
        "Content-Type": "application/json",
        "x-ncp-apigw-timestamp": ts,
        "x-ncp-iam-access-key": NCP_ACCESS_KEY,
        "x-ncp-apigw-signature-v2": _signature("POST", API_URI, ts),
    }


def send_mail(to_addr, subject, body, to_name="", open_pixel_url=None, advertising=False):
    """단건 발송. 실패하면 예외를 그대로 던진다 — 호출부에서 성공/실패를 집계한다.

    open_pixel_url을 주면 본문 HTML 맨 끝에 안 보이는 1x1 이미지를 심는다
    (open_track.py 참고) — 텍스트 템플릿(notice_matching.py)은 그대로 두고
    발송 직전 이 계층에서만 붙인다.

    advertising=True는 marketing_consent로 수신동의를 받은 업체에게 광고성
    정보(notice_matching.draft_email_ad)를 보낼 때만 켠다 — 정보성 알림
    (draft_email_info)은 계속 False. 호출부(dashboard/app.py)가 어떤 템플릿을
    쓰는지 알고 있으니 그쪽에서 값을 넘겨준다.
    """
    if not configured():
        raise MailerNotConfigured(
            "NCP_ACCESS_KEY / NCP_SECRET_KEY / NCP_SENDER_ADDRESS 환경변수가 설정되지 않았습니다. "
            "NCP 콘솔 > 마이페이지 > 계정관리 > 인증키 관리에서 키를 발급받아 넣어주세요.")
    if not to_addr:
        raise ValueError("받는 사람 이메일이 비어 있습니다.")

    html_body = _text_to_html(body)
    if open_pixel_url:
        html_body += f'<img src="{open_pixel_url}" width="1" height="1" alt="" style="display:none">'

    payload = {
        "senderAddress": SENDER_ADDRESS,
        "senderName": SENDER_NAME,
        "title": subject,
        "body": html_body,
        # SENS는 individual=True일 때 수신자 type(TO/CC/BCC)을 넣으면 안 된다(옛 API는 "R").
        "recipients": [{"address": to_addr, **({"name": to_name} if to_name else {})}],
        "individual": True,     # 수신자별로 따로 발송 — 서로의 주소가 안 보인다
        "advertising": bool(advertising),
    }
    r = requests.post(API_HOST + API_URI, headers=_headers(), json=payload, timeout=15)
    if r.status_code not in (200, 201, 202):
        raise RuntimeError(f"NCP 발송 실패 ({r.status_code}): {r.text[:200]}")


def send_bulk(recipients, subject, body):
    """[{업체명,이메일}, ...] 순회 발송. 건별 성공/실패를 리스트로 반환(하나 실패해도 계속)."""
    results = []
    for r in recipients:
        to = r.get("이메일")
        try:
            send_mail(to, subject, body, to_name=r.get("업체명", ""))
            results.append({**r, "발송": "성공"})
        except Exception as ex:
            results.append({**r, "발송": "실패", "사유": str(ex)[:120]})
    return results
