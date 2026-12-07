# A2P 매칭시스템 대시보드 — 배포용 이미지 (오라클 Always Free ARM)
# 빌드 컨텍스트 = "투찰업체 분류" 폴더.  (1.5GB 원본 캐시는 .dockerignore로 제외)
#
#   docker build -t a2p-match .
#   mkdir -p ~/a2p-data   # 최초 1회만 — 재배포해도 안 지워지는 데이터 보관용
#   docker run -d --name a2p -p 8080:8080 \
#     -v ~/a2p-data:/app/data \
#     -e KAPT_KEY="발급키" \
#     -e NCP_ACCESS_KEY="NCP 인증키" -e NCP_SECRET_KEY="NCP 시크릿키" \
#     -e NCP_SENDER_ADDRESS="noreply@a2p.kr" \
#     -e PUBLIC_BASE_URL="http://<서버공인IP>:8080" \
#     -e UNSUB_SECRET="아무 긴 무작위 문자열" \
#     -e PORT=8080 --restart unless-stopped a2p-match
#
# NCP_* 를 안 주면 컨테이너는 정상 기동하되 이메일 발송 버튼만
# "미설정" 오류를 반환한다(mailer.configured() 참고) — 화면 확인은 그대로 가능.
# (2026-07: 네이버 개인 웹메일 SMTP는 2단계인증 없이 로그인이 막혀 있어
# 공용 계정에 못 썼다 — 실측 확인 후 NCP Cloud Outbound Mailer로 전환.)
#
# PUBLIC_BASE_URL 을 실제 서버 주소로 안 바꾸면 메일 속 수신거부 링크가
# 업체 컴퓨터에서 127.0.0.1(자기 자신)로 열려버려 못 누른다 — 배포 시 필수로 지정.
# UNSUB_SECRET 은 수신거부 링크 위·변조 방지용 서명키. 기본값은 개발용이라
# 운영 배포 전 반드시 바꾼다(바꾸면 그 전에 이미 나간 메일의 수신거부 링크는 무효가 됨).
#
# 구 버전(유찰구조 기반)은 aptlist·aptinfo·collect + cache_aptlist.json·
# cache_apts.jsonl(~13MB)이 필요했지만, 지금은 notice_matching.py가 K-APT 공고
# API·a2p.kr API를 실시간으로 직접 불러 지역·세대수를 받아오므로 그 캐시들이
# 런타임에 더 이상 필요 없다 — 이미지가 그만큼 가벼워졌다.
#
# 발송 로그(sent_log.jsonl)·수신거부 목록(unsubscribed.json)·클릭 로그(click_log.jsonl)는
# A2P_DATA_DIR(기본 /app/data)에 쌓인다. 이 경로를 호스트 볼륨으로 마운트해야
# `docker rm -f a2p`로 재배포해도 안 지워진다 — 실측: 마운트 안 하고 재배포했다가
# 수신거부 이력이 통째로 사라진 사고가 있었다. 위 docker run 예시의
# `-v ~/a2p-data:/app/data` 가 바로 이걸 위한 것 — 절대 빼먹지 않는다.
FROM python:3.12-slim

# 한국 시간대 (공고일 표시가 UTC 로 9시간 어긋나지 않도록)
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*
ENV TZ=Asia/Seoul \
    PYTHONUNBUFFERED=1

WORKDIR /app

# 의존성 먼저 (레이어 캐시)
COPY dashboard/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# 런타임 코드
COPY config.py classify.py fields.py vendor_data.py notice_matching.py mailer.py \
     send_log.py unsubscribe.py link_crypto.py click_track.py open_track.py \
     marketing_consent.py history_match.py decision_log.py ai_classify.py email_sources.py ./
COPY dashboard/ ./dashboard/

# 런타임 데이터 (~28MB) — 조회 인덱스만. 공고·단지 정보는 실시간 API로 받는다.
# domain_status.json은 이메일 도메인 MX 사전검사 결과(email_domain_check.py 산출) —
# 죽은 도메인 발송 제외에 쓴다. 없으면 아무것도 안 거르므로 필수는 아니지만 넣어준다.
COPY vendor_index.json price_table.json phonebook.json email_book.json domain_status.json ./

RUN mkdir -p /app/data

ENV KAPT_KEY="" \
    NCP_ACCESS_KEY="" \
    NCP_SECRET_KEY="" \
    NCP_SENDER_ADDRESS="" \
    PUBLIC_BASE_URL="" \
    UNSUB_SECRET="" \
    A2P_DATA_DIR="/app/data"

# 워커 1개만 쓴다 — app.py의 모집중 공고 캐시(_cache)가 프로세스 메모리에 있어서
# 워커가 2개면 서로 다른 캐시를 따로 들고 있게 된다. 그러면 같은 사람의 요청도
# 어느 워커로 가느냐에 따라 빠르다/느리다가 들쭉날쭉해진다(실측: "서버가 불안정하다"는
# 증상의 원인이었음). 대신 --threads로 동시 요청은 처리한다(내부 도구라 트래픽 적음).
# 모집중 공고 새로고침이 a2p.kr 상세 조회를 건별로 하느라 수십 초 걸릴 수 있어 timeout 넉넉히
WORKDIR /app/dashboard
CMD gunicorn app:app --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 8 --timeout 300
