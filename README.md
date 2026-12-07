# A2P 매칭서비스

아파트장터(a2p.kr)에 새 입찰 공고가 올라오면, 그 공고에 맞는 공급업체를 골라 이메일로 안내하는 서비스입니다. 운영자 대시보드와 평일 자동발송으로 구성됩니다.

```
공고 수집(공공데이터 V3 + a2p.kr) → 분야·유형 분류(키워드 + 애매한 제목만 Claude)
→ 업체 후보(지역×분야×유형 낙찰 이력) → 이력 유사도로 재정렬·관련성 판정
→ 발송 대상 거르기 → 광고/정보성 템플릿 → 빈도 제한·수신거부 → NCP 메일 발송
```

## 파일 구성

| 구분 | 파일 | 역할 |
|---|---|---|
| 분류 | `fields.py`, `classify.py` | 분야 키워드 사전(순서 = 우선순위), 키워드 충돌 보정, 유형 판정 |
| | `ai_classify.py` | 애매한 제목만 Claude Sonnet으로 분류. 결과 저장, 하루 300회 상한, 실패 시 규칙 결과 사용 |
| 공고 | `notice_matching.py` | 공고 수집(입찰공고 V3), a2p.kr 상세 보강, 메일 템플릿(정보성/광고) |
| 매칭 | `vendor_data.py` | 업체 후보 조회, 연락처, 이메일 출처 정책 |
| | `history_match.py` | 투찰 이력 유사도로 재정렬, 관련성 낮음 판정, 근거 공고 |
| 발송 | `mailer.py` | NCP SENS Mail v2 |
| | `send_log.py`, `unsubscribe.py`, `marketing_consent.py`, `email_sources.py` | 발송 기록, 수신거부, 광고 수신동의, 직접 수집 이메일 출처 |
| | `click_track.py`, `open_track.py`, `link_crypto.py` | 클릭·열람 추적, 링크 토큰 암호화 |
| 화면 | `dashboard/app.py`, `dashboard/templates/` | 대시보드(공고 매칭, 업체DB, 이메일 수집, 수신거부·동의 목록), 발송 API |
| 자동발송 | `dashboard/auto_send.py` | 평일 10시 자동발송(범위·건너뛰기 규칙, 시작일, 긴급정지) |
| 재생성 | `collect.py`, `전량수집.py`(+`aptinfo.py`, `aptlist.py`, `suui.py`) | 5년치 입찰결과·참여업체 원본 수집 |
| | `vendor_index_생성.py`, `이력인덱스_생성.py` | 업체 인덱스, 이력 인덱스(`history_index.pkl.gz`) 생성 |
| | `email_domain_check.py` | 이메일 도메인 MX 검사 |
| | `ai_분류_백테스트.py`, `ai_분류_표본_*.json` | 분류 정확도 백테스트(실제 투찰업체 주력분야를 정답으로 사용) |

## 데이터 파일 (저장소에 없음, 별도 전달)

업체 데이터는 저장소에 넣지 않고 파일로 따로 전달합니다. 코드와 같은 폴더에 두면 됩니다.

| 파일 | 내용 |
|---|---|
| `vendor_index.json` | 업체 낙찰 이력 `업체키\|지역\|분야\|유형` → 투찰·낙찰·최근낙찰일 등(공공데이터로 생성) |
| `price_table.json` | 분야·유형·세대구간별 낙찰금액 |
| `phonebook.json`, `email_book.json` | 업체 전화·이메일 |
| `domain_status.json` | 반송되는 이메일 도메인 |
| `history_index.pkl.gz` | 이력 유사도 인덱스(`이력인덱스_생성.py`로 생성) |

공공데이터포털 인증키는 환경변수 `KAPT_KEY` 또는 같은 폴더의 `kapt_key.txt`(저장소 제외)로 넣습니다.

## 운영 (Oracle Cloud 서버, 컨테이너 `a2p`, 포트 8080)

- **배포**: 바뀐 파일을 서버로 복사하고 `docker cp`로 컨테이너에 넣은 뒤 `docker restart a2p`.
  - ⚠ 서버의 `redeploy.sh`는 **쓰지 마세요.** 예전 코드로 되돌아가 공고 0건, 메일 401이 다시 생깁니다.
- **데이터 폴더**: 서버 `~/a2p-data` = 컨테이너 `/app/data`
  - 발송·클릭·열람 기록, 수신거부·동의 목록, 수집 이메일
  - 키 파일: `ncp_keys.json`, `anthropic_key.json`
  - 이력 인덱스: `history_index.pkl.gz`
- **자동발송**: 서버 예약작업이 평일 10:00(KST)에 `docker exec -w /app/dashboard a2p python3 auto_send.py` 실행
  - 미리보기: `--dry-run`, 특정 날짜 가정: `--date YYYY-MM-DD`
  - **긴급 정지**: `~/a2p-data/auto_send_off` 파일이 있으면 발송하지 않습니다. 2026-12 현재 이 파일로 정지 중입니다.
- **환경변수**: `KAPT_KEY`(공공데이터), `NCP_ACCESS_KEY`/`NCP_SECRET_KEY`/`NCP_SENDER_ADDRESS`, `SITE_PASSWORD`, `UNSUB_SECRET`, `FLASK_SECRET_KEY`, `PUBLIC_BASE_URL`, `A2P_DATA_DIR`
  - 선택: `AUTO_START_DATE`, `AUTO_DAILY_MAX`(3000), `SEND_DAILY_CAP`(1), `SEND_WEEKLY_CAP`(5), `EMAIL_SOURCE_ONLY`(1), `AI_DAILY_MAX`(300)

## 지켜야 할 규칙

- **이메일 출처**: 발송에는 ① 대시보드 '이메일 수집'에서 사람이 직접 확인하고 출처 페이지와 함께 기록한 이메일, ② 광고 수신동의 업체의 이메일만 씁니다(`EMAIL_SOURCE_ONLY=1`). 기존 연락처 파일(`email_book.json`)의 이메일은 수신동의 업체만 씁니다.
- **자동 수집 금지**: 홈페이지에서 프로그램으로 이메일을 자동 수집하는 기능은 만들지 않습니다(정보통신망법 제50조의2).
- **광고성 메일**: 제목에 `(광고)`를 붙이고, NCP에 `advertising: true`로 보냅니다. 수신동의 업체에만 보냅니다.
- **미동의 업체**: 정보성 템플릿으로 보내고, 하루 1회·7일 5회로 제한합니다. 모든 메일에 수신거부 링크를 넣습니다.

## 공공데이터 API 주의

- V2는 폐기됐습니다. 공고는 `ApHusBidPblAncInfoOfferServiceV3`, 결과·참여업체는 `ApHusBidResultNoticeInfoOfferServiceV3`, 단지는 `AptBasisInfoServiceV5`를 씁니다.
  - ⚠ `collect.py`·`config.py`의 결과 API 상수는 아직 V2라, 원본을 다시 수집하려면 V3로 바꿔야 합니다.
- 날짜 형식: 공고 API는 `YYYYMMDD`, 결과 API는 `YYYY-MM-DD`
- bidState 코드: 공고 API는 1·2·3이 모두 진행 중입니다. 결과 API는 4 = 유찰, 5·9·10 = 낙찰, 6·7 = 재공고로 대체(집계 제외)입니다.
- 오류도 정상 JSON으로 옵니다. `response` 키가 없으면 오류로 처리하세요.
