# 손혁킹 — 데이터 출처와 재생성 방법

화면은 `index.html` 한 파일로 동작하고(외부 라이브러리·CDN 없음), 데이터는 두 갈래로 들어옵니다.

1. **내장 6개 기업** — 아래 SEC 공시·에르메스 IR과 야후 파이낸스에서 뽑아 `index.html` 안에 넣어 둔 값. `file://` 로 열어도 바로 보입니다.
2. **미국 전 상장사 실시간 조회** — `server.py` 가 SEC·야후에서 직접 받아 계산합니다. `run.bat` / `run.sh` 로 실행.

---

## 1. 서버 모드 (`server.py`)

### API

| 경로 | 설명 |
|---|---|
| `GET /api/tickers?q=...&limit=12` | SEC `company_tickers.json` 기반 미국 상장사 티커·회사명 검색 (24시간 캐시) |
| `GET /api/company/{ticker}` | 5개년 연간 실적 + 분기 TTM 밸류에이션 + 주가 (15분 캐시) |
| `GET /api/company/{ticker}?refresh=1` | 캐시를 무시하고 다시 조회 |
| `GET /api/health` | 서버 상태·상장사 수 |
| `GET /screener.json` · `GET /api/screener` | 나스닥 스크리너 6,942종목 경량 JSON (약 552KB, 5분 캐시) |
| `GET /api/rates` | 미국 기준금리 목표범위 · 국채 10년물 · 1년물(2년물 참고) 추이 — 5년 주별·1년 일별·연도별·월별 (6시간 캐시) |
| `GET /api/rates?market=eu` | 프랑스·유로존 — ECB 예금금리·주요 재융자금리(MRO) + 프랑스 국채 TEC 1년·2년·10년 추이 (12시간 캐시, 실패 시 `rates-fr.json` 시드) |

### 캐시 (`cache/`)

| 파일 | TTL |
|---|---|
| `company_tickers.json` | 24시간 |
| `facts/CIK##########.json.gz` (companyfacts 원본) | 12시간 |
| `sub/CIK##########.json.gz` (업종·결산월·거래소) | 7일 |
| `company/{TICKER}.json.gz` (완성된 조회 결과) | 15분 |
| `fx/{CUR}.json.gz` (환율) | 6시간 |
| `rates.json` (미국 금리 시계열) | 6시간 |
| `rates-fr.json` (프랑스·유로존 금리 시계열) | 12시간 |

### 5개년 연간 재무

- 원천: SEC `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`
- 결산일 탐지: 다음 태그들의 1년(340~380일) 구간 값을 모아 결산일 후보를 만들고 최근 5개 사용
  `EarningsPerShareDiluted` `RevenueFromContractWithCustomerExcludingAssessedTax` `Revenues`
  `NetIncomeLoss` `NetCashProvidedByUsedInOperatingActivities` `OperatingIncomeLoss`
- 같은 기간을 여러 공시가 보고하면 **가장 최근 제출(filed)** 값을 사용(정정·비교표 반영)
- 태그 폴백 체인(앞에서부터 값이 있는 것):

| 항목 | us-gaap |
|---|---|
| 매출 | `RevenueFromContractWithCustomerExcludingAssessedTax` → `…IncludingAssessedTax` → `Revenues` → `SalesRevenueNet` → `RevenuesNetOfInterestExpense` → `InterestAndDividendIncomeOperating` … |
| 매출원가 | `CostOfRevenue` → `CostOfGoodsAndServicesSold` → `CostOfGoodsSold` → `CostOfServices` |
| 매출총이익 | `GrossProfit` (없으면 매출−매출원가) |
| R&D / S&M / G&A | `ResearchAndDevelopmentExpense` / `SellingAndMarketingExpense`·`MarketingExpense` / `GeneralAndAdministrativeExpense` (없으면 `SellingGeneralAndAdministrativeExpense`) |
| 영업이익 | `OperatingIncomeLoss` (없으면 세전이익 → 순이익+법인세) |
| 세전이익 / 법인세 / 순이익 | `IncomeLossFromContinuingOperationsBeforeIncomeTaxes…` / `IncomeTaxExpenseBenefit` / `NetIncomeLoss` |
| OCF / CapEx | `NetCashProvidedByUsedInOperatingActivities` / `PaymentsToAcquirePropertyPlantAndEquipment` 외 |
| 희석 EPS / 희석주식수 | `EarningsPerShareDiluted` / `WeightedAverageNumberOfDilutedSharesOutstanding` |

- **IFRS 기업**(20-F/40-F, 예: TSM)은 `ifrs-full` 태그로 자동 전환:
  `Revenue` `CostOfSales` `ProfitLossFromOperatingActivities` `ProfitLossBeforeTax` `ProfitLoss`
  `CashFlowsFromUsedInOperatingActivities` `PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities` 등
- **통화**: 공시 통화가 USD가 아니면(예: ASML EUR, NVO DKK) `{CUR}USD=X` 현재 환율로 환산해 달러로 표시하고 화면에 안내 문구를 띄웁니다.
- **액면분할**: 야후 `events=split` 의 분할 내역을 받아, 해당 값의 **공시일 이후** 발생한 분할만큼 과거 EPS·주당매출·주식수를 현재 기준으로 환산합니다(중복 조정 방지).

### 분기 TTM

`TTM = 직전 회계연도 합계 + 당해 YTD − 전년 동기 YTD` (같은 기간 길이끼리 비교, ±12일 허용)
- YTD 값은 10-Q/10-K 원장에서 (시작일, 종료일) 단위로 모으고 가장 최근 공시를 사용
- 공시일(`filed`)부터 계단식으로 적용 → 1년 일봉 차트의 그 시점 PER·PSR
- 각 행에 `fcfRatio`(TTM FCF 비율 %, `(OCF−CapEx)÷매출×100`)를 같이 담습니다. 현금흐름표·매출은 태그 체인 전체를 합쳐(`ttm_merge`) 쓰므로 태그가 바뀌거나 한 분기가 비어도 구멍이 생기지 않습니다. **CapEx 태그가 없는 기업(은행 등)은 FCF가 성립하지 않으므로 `fcfRatio`를 비웁니다 — CapEx를 0으로 메우면 OCF를 FCF처럼 보여 주게 됩니다.**
- EPS 태그가 없는 기업은 `순이익 TTM ÷ 희석주식수 TTM` 으로 대체

### 금리 (기준금리 · 10년물 · 1년물)

- 원천: FRED 공개 CSV — `https://fred.stlouisfed.org/graph/fredgraph.csv?id={ID}`
  - `DFEDTARU` / `DFEDTARL` — 연준 기준금리 목표범위 상단·하단 (%)
  - `DGS10` / `DGS1` / `DGS2` — 미 재무부 국채 10년물·1년물·2년물 일별 금리 (%)
- 화면 구성: 상단 KPI 3개(기준금리 · 10년물 · 1년물) → 연도별(5년) / 월별(1년) 비교표 → `10Y−1Y`·`2년물` 참고 열
- 표 값은 각 연도·월의 마지막 거래일 종가, 2026년은 최신 관측일
- 생성: `python3 build/build_rates.py` → `build/rates_data.json`, `--embed` 로 `index.html` 의 `<script id="fvrates">` 교체
- 서버가 FRED 에 닿지 못하면 저장소의 `rates.json`(같은 코드로 받아 둔 시드)을 그대로 응답
- 유로(EUR) 종목은 `market=eu` 로 **프랑스·유로존 금리**를 쓴다. 유로존 정책금리는 ECB 예금금리(`ECBDFR`)를 기준으로 쓰고 주요 재융자금리(`ECBMRRFR`)를 참고값(MRO)으로 함께 표시한다. 프랑스 국채는 Banque de France Webstat FM 데이터셋의 **상수만기금리(TEC)** 1·2·10년(`FM.D.FR.EUR.FR2.BB.FRMOYTEC1/2/10.HSTA`)이며, 1년물은 BTF, 10년물은 OAT 기준 금리다. 54MB CSV를 12시간마다 스트리밍으로 받아 3개 계열만 남기고, 요청은 저장된 스냅샷으로 바로 응답한 뒤 배경에서 갱신한다.

### 주가

- 5년 주봉: `https://query1.finance.yahoo.com/v8/finance/chart/{t}?range=5y&interval=1wk&events=split`
- 1년 일봉: 같은 API `range=1y&interval=1d`
- 실패하면 `query2` 로 자동 재시도

---

---

## 2. 스크리너 데이터 (`screener.json`)

- 원천(둘 중 하나): 나스닥 스크리너 화면에서 내려받은 CSV(`Symbol, Name, Last Sale, % Change, Market Cap, Volume, Country, Sector, Industry`) 또는 같은 자료를 주는 나스닥 스크리너 API(`api.nasdaq.com/api/screener/stocks?...&download=true`)
- 생성: `python3 build/fetch_screener.py --out screener.json --asof 2026-12-24` (API 직접 수집, 권장)
  또는 `python3 build/build_screener.py <nasdaq_screener_*.csv> screener.json 2026-12-24` (CSV 입력, 세 번째 인자를 빼면 CSV 저장 시각의 미국 동부 날짜)
- API 요청에는 Chrome 클라이언트 힌트 헤더(`sec-ch-ua`·`sec-fetch-*`)까지 보내야 응답이 온다(2026-12-21 확인, UA만 보내면 타임아웃). `fetch_screener.py`에 반영해 둠.
- 검증: `python3 build/verify_screener.py screener.json` — 기준일·주가·등락률을 야후 일봉 종가와 15종목 대조
- **`asOf`는 내려받은 날이 아니라 실제로 마감이 끝난 미국 장 세션 날짜**를 적는다. 나스닥 EOD 자료는 장 마감 뒤에도 직전 세션까지만 주는 시간대가 있어, 밤에 받은 파일이 하루 전 세션일 수 있다(2026-12-17 09시 KST 확인: 12/15 종가까지 제공).
- 포맷: 열 지향 배열 (`rows: [symbol, name, lastSale, %chg, marketCap($M), volume, countryIdx, sectorIdx, industryIdx]`)
  + 섹터/국가/산업 사전(`sec`·`ct`·`ind`) + 워런트·유닛·권리증 행 인덱스(`w`), 행 순서는 원천 순서(티커 가나다), 화면은 시총 내림차순으로 시작
- 1MB 이하(약 552KB) 유지, 브라우저는 50개씩 페이징해 렌더링
- CSV를 새로 받으면 화면의 **CSV 올리기** 버튼으로도 같은 포맷을 만들 수 있다

## 3. 내장 6개 기업 데이터

| 티커 | 회사 | 회계연도 | 사용한 10-K |
|---|---|---|---|
| GOOGL | Alphabet Inc. | 12월 결산 2021~2025 | FY2025(2026-02-05 제출, 0001652044-26-000018), 부문 매출 2021~2022는 FY2023 10-K(0001652044-24-000022) |
| META | Meta Platforms, Inc. | 12월 결산 2021~2025 | FY2025(2026-01-29, 0001628280-26-003942), FY2024(0001326801-25-000017), FY2023(0001326801-24-000012) |
| MSFT | Microsoft Corp. | 6월 결산 FY22~FY26 | FY2026(2026-07-29, 0001193125-26-323660), FY2024(0000950170-24-087843) |
| MO | Altria Group, Inc. | 12월 결산 2021~2025 | FY2025(2026-02-25, 0000764180-26-000017), FY2023(0000764180-24-000018) |
| LHX | L3Harris Technologies | 12월 말 52/53주 결산 2021~2025 | FY2025(2026-02-12, 0000202058-26-000015), FY2022(0000202058-23-000014) |
| RMS.PA | Hermès International SCA (Euronext Paris, EUR) | 12월 결산 2021~2025 | SEC 공시 없음 → 에르메스 IR 연간보고서(URD 2025)·실적발표(2021-02-18, 2022-02-17, 2024-02-09, 2025-02-14, 2026-02-12)·H1/Q1/Q3 2026 보고서 |

- 재무 수치: SEC `companyfacts`(XBRL) 10-K 연결 값 + 10-K 주석 표(부문 매출).
- 서버 모드에서는 이 6개 기업의 **부문 매출·주석 보강값은 내장값을 그대로** 쓰고, 주가와 PER·PSR만 최신 주가로 다시 계산합니다.
- RMS.PA는 EUR 그대로 표기합니다(달러 환산 없음). `currency:"EUR"` 필드가 있으면 화면이 `€`로 표시합니다.
- RMS.PA TTM: 2025-06-30(H1 2025, 2025-07-30 공시) · 2025-12-31(2026-02-12) · 2026-03-31(Q1 매출만, 2026-04-15) · 2026-06-30(H1 2026, 2026-07-29) · 2026-09-30(9M 매출만, 2026-10-22). 매출만 나온 분기는 TTM 매출(PSR)만 갱신하고 EPS·FCF 비율은 직전 반기 TTM을 유지합니다.

## 4. 계산 정의

- **FCF** = OCF − CapEx(유형자산 취득). 회사가 따로 공시하는 FCF가 있으면(META = OCF − 순CapEx − 금융리스 원금 상환, RMS.PA = 회사 발표 '조정 FCF') 표에 한 줄 더 표시하고, 각주에 두 값의 차이를 적습니다. **FCF 비율·막대그래프·FCF 마진은 사이트 기본 FCF(OCF − CapEx) 기준**입니다. CapEx가 없으면 FCF·FCF 비율 모두 표시하지 않습니다.
- **FCF 비율** = FCF / 매출.
- **주당** = 매출·영업이익·OCF ÷ 희석주식수(`shares`, 없으면 순이익÷희석EPS). 5개년 표에서 각 총액 바로 아래 줄에 주당 값과 주당 증감률을 함께 표시.
- **3년 CAGR** = (최근 회계연도 ÷ 3년 전 회계연도)^(1/3) − 1. FCF 비율은 %p 차이.
- **5년 PER/PSR** = 주봉 종가 ÷ 연간 EPS·주당매출(회계연도 말 기준 선형보간).
- **1년 PER/PSR** = 일봉 종가 ÷ 분기 TTM EPS·주당매출(공시일부터 계단식 적용).
- **FCF 비율 밴드** = 위 FCF 비율을 PER·PSR 차트에 한 줄 더 겹칩니다(5년은 연간 값 보간, 1년은 분기 TTM 계단). 다른 지표와 같이 **시작점 높이를 맞춘 정규화 스케일**을 쓰고, 오른쪽 축은 PSR·FCF(%)·주가 열을 나눠 표기합니다. `FCF 비율 겹치기` 토글로 켜고 끕니다.
- **GOOGL 투자평가이익 제외 PER** = TTM EPS − (2026년 상반기 평가이익 $135.7B × (1−법인세 27%)) ÷ 희석주식수.
- **생키**: 부문 매출이 공시되면 부문→매출→매출총이익→영업이익→순이익. 부문 매출이 없으면(단일 총매출) 열을 하나 줄여 `총매출 → 매출총이익 → 영업이익 → 순이익` 으로 이어 붙입니다. 매출원가 미공시 금융업 등은 매출총이익=영업이익으로 표시하고 각주에 명시.

## 5. 재생성 (내장 데이터)

```
python3 build/make_site_data.py          # build/*.json → build/site_data.json
python3 -c "d=open('build/site_data.json').read(); t=open('build/index.template.html').read(); open('index.html','w').write(t.replace('__DATA__',d))"
```

원시 SEC 덤프(`build/sec/*.json`, 15MB)는 정리했으므로 다시 만들려면 `build/build_core.py`·`build/build_val.py` 상단의 경로대로 `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`과 `https://query1.finance.yahoo.com/v8/finance/chart/{티커}?range=5y&interval=1wk`(및 `range=1y&interval=1d`)을 다시 받아 두면 됩니다.

## 6. 검증

- `python3 build/audit.py` — 내장 5개 티커 × 4개 탭 × 연도 5개 × 밸류에이션 2모드를 1280×720·390×844에서 순회하며 JS 에러, 가로 스크롤, SVG 텍스트 겹침 검사. **결과 0건**
- `python3 build/test_interact.py` — 티커/탭/연도 전환, PNG 다운로드, 검색, CSV 가져오기까지 점검(`file://` 모드). **에러 0**
- `python3 build/prewarm.py NVDA AAPL KO` — 서버 캐시 예열(브라우저 없이 API 경로 검증)
- `python3 build/live_check.py` — 로컬 서버 + 헤드리스 크롬으로 `NVDA·AAPL·KO` × 4개 탭 × 데스크톱/모바일 렌더링, JS 에러 0, 텍스트 겹침 0, 가로 넘침 0 확인. 캡처는 `screens/live-nvda.png`
- `python3 build/mass_test.py` — 40개 종목(대형주·은행·REIT·적자기업·외국기업 ADR 포함) 일괄 조회. 실패 1건(엑손모빌 티커가 신설 지주회사 CIK로 매핑되어 10-K 없음), 나머지 정상
