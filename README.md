# 주식앱 — 미국 전 상장사 실시간 조회

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/sonhyuk2020-ctrl/Kim)

**웹 링크(설치 없이 바로 열기)** — https://finviz-tool.onrender.com/
(정적 미리보기 — https://rawcdn.githack.com/sonhyuk2020-ctrl/Kim/main/index.html · 스크리너 JSON은 서버/Render 에서만 읽습니다)

미국 상장사 **아무 티커나** 검색하면 SEC 공시(XBRL)와 야후 파이낸스에서 실적·주가를 받아
한 화면에 5개 탭으로 보여줍니다.

- 📋 **스크리너** — 나스닥 전 종목 6,942개를 필터·정렬해 보고, 행을 누르면 바로 그 종목 분석
- 손익 흐름도(생키)
- 5개년 실적 표 · 증감률 · 3년 CAGR · 매출/영업이익/OCF **주당 보조 줄**
- 5개년 실적 막대그래프 3종
- 손익 흐름도 노드마다 **전년 대비(YoY) 증감률** — ▲초록/▼빨강, 전년 같은 항목 기준
- PER · PSR · FCF 비율 · 주가 추이 (5년/1년) + **금리 표**(미국 종목=미국 Fed·미 국채, 유로 종목=ECB·프랑스 OAT TEC, 연도별/월별) + 차트 금리·FCF 비율 겹치기

## 함께 붙은 공개 앱

같은 서버에서 아래 두 앱도 로그인 없이 바로 열립니다.

- **채권앱** — https://finviz-tool.onrender.com/bond (미국채 만기별 수익률 곡선·금리 추이·입찰·프라이머리 딜러 거래량·채권 가격 계산기)
- **포트폴리오** — https://finviz-tool.onrender.com/portfolio (매수 종목·시점별 백테스트, 낙폭·연도별 수익률·종목 기여도)

API: `GET /bond/api/load`·`GET /bond/api/refresh`, `GET /portfolio/api/load`·`POST /portfolio/api/backtest`

## 실행 (30초)

**Windows** — `run.bat` 더블클릭

**Mac / Linux** — 터미널에서
```sh
chmod +x run.sh && ./run.sh
```

그러면 서버가 뜨고 브라우저가 `http://127.0.0.1:8765` 로 자동으로 열립니다.
(8765 포트가 사용 중이면 8766, 8767 … 로 자동 변경됩니다. 콘솔에 표시된 주소를 쓰세요.)

준비물은 **Python 3.8 이상** 하나뿐입니다. `pip install` 은 필요 없습니다(표준 라이브러리만 사용).

## 클라우드(Render)에 올려 어디서나 쓰기

위쪽 **Deploy to Render** 버튼을 누르면 저장소가 그대로 무료 웹 서비스로 배포됩니다.
`render.yaml` 이 `python3 server.py` 로 실행하고, Render 가 넘겨주는 `PORT` 환경변수에 맞춰
`0.0.0.0:$PORT` 로 서버가 뜹니다(브라우저 자동 열기는 하지 않음).

```sh
PORT=10000 python3 server.py   # 클라우드와 같은 방식으로 로컬에서 확인
```

무료 플랜은 한동안 접속이 없으면 잠들고, 첫 접속 때 다시 뜨면서 몇 초 걸릴 수 있습니다.
`cache/` 는 재시작하면 비워지므로 처음 조회하는 종목은 다시 SEC 에서 받아옵니다.

## 사용법

1. 앱을 열면 **📋 스크리너** 탭에 나스닥 6,942개 종목이 시총순으로 바로 뜹니다.
   - 티커·종목명 검색, 섹터·국가·시총 구간 필터, 워런트·유닛 제외, 컬럼 헤더 정렬
   - **행을 누르면** 그 티커를 자동 조회해 손익 흐름도·5개년 실적·밸류에이션 화면으로 넘어갑니다
   - 워런트·유닛·권리증은 SEC 재무제표가 없어 안내와 함께 보통주 티커를 제안합니다
2. 상단 검색창에 티커나 회사명을 입력합니다. (`AAPL`, `NVIDIA`, `코카콜라`는 `coca`)
   - 미국 상장사 1만여 개의 티커·회사명 자동완성이 뜹니다.
3. 목록에서 고르면 1~5초 뒤 탭이 모두 채워집니다.
   - 상단 칩(`GOOGL META MSFT MO LHX RMS.PA`)은 기본 내장 6개 기업입니다. 에르메스는 `RMS.PA`·`RMS`·`에르메스`·`Hermes` 어느 것으로 검색해도 열립니다(유로 € 표기).
   - 처음 조회하는 종목은 SEC 원본을 새로 받아오므로 몇 초 걸립니다. 다음부터는 15분간 캐시.
4. 탭 전환·회사 전환은 즉시 됩니다.
5. 스크리너 탭의 **CSV 올리기** 버튼에 새 나스닥 스크리너 CSV(`nasdaq_screener_*.csv`)를 넣으면 표가 즉시 그 파일로 바뀝니다.

## 인터넷

- **SEC EDGAR** (회사 목록·재무제표): https://www.sec.gov / https://data.sec.gov
- **Yahoo Finance** (주가·액면분할): https://query1.finance.yahoo.com

방화벽·사내망에서 위 주소가 막혀 있으면 조회가 되지 않습니다.
오류가 나면 화면 상단에 이유가 표시되고 `다시 시도` 버튼이 나옵니다.

## 폴더

```
index.html       화면 (서버 모드 · file:// 모드 모두 동작)
server.py        로컬 서버 (Python 표준 라이브러리만) — / 말고 /bond · /portfolio 도 서빙
bond/            채권앱 정적 파일 (index.html · data.js · hist50.js)   ← /bond
bond_core.py     채권앱 백엔드 (/bond/api/load · /bond/api/refresh)
portfolio/       포트폴리오 정적 파일 (index.html · data.js)          ← /portfolio
portfolio_core.py 포트폴리오 백엔드 (/portfolio/api/load · /portfolio/api/backtest)
screener.json    나스닥 스크리너 6,942종목 경량 데이터 (약 552KB)
run.bat          Windows 실행
run.sh           Mac/Linux 실행
render.yaml      Render 무료 배포 설정 (1클릭 배포)
cache/           자동 생성되는 캐시 (지워도 됩니다)
screens/         실행 화면 캡처 (개발용, 저장소에는 선택)
DATA.md          데이터 출처·계산식·검증 방법
build/           데이터 생성/검증 스크립트 (개발용, 저장소에는 선택)
```

## 참고

- `index.html` 을 서버 없이(`file://`) 열어도 **내장 6개 기업**과 **CSV/JSON 직접 입력**은 그대로 동작합니다.
  다만 미국 전 상장사 자동 조회는 브라우저 보안(CORS) 때문에 서버 모드에서만 됩니다.
- `cache/company_tickers.json` 은 24시간, 종목별 조회 결과는 15분, SEC 원본은 12시간 캐시합니다.
  강제로 새로 받으려면 `cache/` 폴더를 지우세요.
- 일부 기업은 SEC XBRL에 EPS·주식수 태그가 없어 PER·PSR이 `—` 로 표시됩니다(예: V).
  손익·현금흐름·주가는 정상 표시됩니다.
