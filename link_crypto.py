"""이메일 안 링크(수신거부·공고클릭)가 공유하는 암호화 유틸.

두 기능 다 "이메일 주소·업체명 같은 정보를 URL에 평문으로 안 남기고, 나중에
클릭됐을 때 그 정보를 다시 복원"해야 하는 같은 문제라 하나로 합쳤다.
Fernet(대칭키 인증 암호화)을 쓴다 — 위조 방지(서명)와 내용 은닉(암호화)을 동시에 해준다.

    export UNSUB_SECRET=아무_긴_무작위_문자열   # 두 기능이 이 키 하나를 같이 쓴다
"""
import os
import json
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

SECRET = os.environ.get("UNSUB_SECRET") or "a2p-unsub-dev-secret-바꿔주세요"


def _fernet():
    # Fernet 키는 32바이트 url-safe base64여야 해서, 사람이 정한 문자열을
    # SHA-256으로 해시해 정확히 32바이트로 맞춘 뒤 인코딩한다.
    key = base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode("utf-8")).digest())
    return Fernet(key)


def encode(data: dict) -> str:
    return _fernet().encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8")).decode("utf-8")


def decode(token: str):
    """복호화 실패(위조·만료·형식오류)면 None."""
    try:
        raw = _fernet().decrypt((token or "").encode("utf-8"))
        return json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, TypeError):
        return None
