#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
주식앱 — 로컬 서버 (미국 전 상장사 실시간 조회)

  python3 server.py            # http://127.0.0.1:8765 자동 실행 + 브라우저 열기
  python3 server.py --port 9000 --no-browser
  PORT=10000 python3 server.py # 클라우드(Render 등): 0.0.0.0:$PORT 로 바인딩, 브라우저 안 염

Python 3.8+ 표준 라이브러리만 사용합니다. (pip install 불필요)

  GET  /                       index.html + 정적 파일
  GET  /api/health             서버 상태
  GET  /api/tickers?q=appl     미국 상장사 티커·회사명 자동완성 (SEC EDGAR 목록, 24h 캐시)
  GET  /api/company/AAPL       연간 5개년 실적 + 분기 TTM 밸류에이션 + 주가 (15분 캐시)
  GET  /api/rates              미국 기준금리·국채 10년물·1년물 추이 (5년 주별 + 1년 일별, 6h 캐시)
  GET  /api/rates?market=eu    프랑스·유로존 금리 — ECB 예금·주요재융자금리 + 프랑스 국채 TEC 1·2·10년 (12h 캐시)
  GET  /bond                   채권앱 — 미국채 금리·수익률 곡선·입찰·거래량 (bond/ 정적 + bond_core.py)
  GET  /bond/api/load          채권앱 스냅샷 (15분 캐시)
  GET  /bond/api/refresh       채권앱 강제 갱신
  GET  /portfolio              포트폴리오 — 주식 백테스트 (portfolio/ 정적 + portfolio_core.py)
  GET  /portfolio/api/load     포트폴리오 기본 예시 결과 (기본 캐시)
  GET  /train3d                기차게임 3D — 서울 지하철 3D 생존 추격전 (train3d/ 정적, Three.js 자체 호스팅)
  GET  /train3d/three.module.js Three.js r160 ES module (외부 CDN 없이 같은 오리진에서 서빙)
  WS   /train3d/ws             기차게임 3D 머리잡기 온라인 1:1 PvP (RFC 6455 WebSocket, 같은 포트·표준 라이브러리)
  POST /portfolio/api/backtest 포트폴리오 백테스트 실행

데이터 출처
  · SEC EDGAR company_tickers.json      미국 등록 상장사 목록
  · SEC EDGAR companyfacts (XBRL)       10-K/10-Q 재무제표 원장
  · SEC EDGAR submissions                업종(SIC)·결산월·거래소
  · Yahoo Finance chart API              5년 주봉 / 1년 일봉 종가, 액면분할
  · FRED (미 재무부 국채금리·연준 기준금리)  기준금리 목표범위, 1·2·10년물 일별 금리
  · FRED ECBDFR·ECBMRRFR (ECB)            유로존 예금금리·주요 재융자금리
  · Banque de France Webstat FM (TEC)     프랑스 국채 상수만기금리 1·2·10년
"""
from __future__ import annotations

import argparse
import base64
import bisect
import csv
import gzip
import hashlib
import io
import json
import math
import os
import random
import re
import socket
import struct
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "cache")
COMPANY_DIR = os.path.join(CACHE_DIR, "company")
FACTS_DIR = os.path.join(CACHE_DIR, "facts")

DEFAULT_PORT = 8765
PORT_TRIES = 12
HOST = "127.0.0.1"      # 로컬 실행 기본값
PUBLIC_HOST = "0.0.0.0"  # PORT 환경변수가 있으면(클라우드) 이 주소로 바인딩

SEC_UA = "FinvizTool/1.0 (contact@example.com)"          # SEC 필수 User-Agent
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK%010d.json"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s%s"

TTL_TICKERS = 24 * 3600      # 상장사 목록 24시간
TTL_FACTS = 12 * 3600        # companyfacts 원본 12시간
TTL_SUBMISSIONS = 7 * 86400  # 회사 메타 7일
TTL_COMPANY = 15 * 60        # 조회 결과 15분

MAX_FY = 5                   # 표에 보여줄 회계연도 수
TTM_YEARS = 4                # TTM 밸류에이션 대상 기간(년)

VERBOSE = True


# ----------------------------------------------------------------------------
# 공통
# ----------------------------------------------------------------------------
class ToolError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def log(*a):
    if VERBOSE:
        sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), " ".join(str(x) for x in a)))
        sys.stdout.flush()


def ensure_dirs():
    for d in (CACHE_DIR, COMPANY_DIR, FACTS_DIR):
        os.makedirs(d, exist_ok=True)


def _read_cache(path, ttl):
    try:
        if time.time() - os.path.getmtime(path) > ttl:
            return None
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_cache(path, obj, compress=False):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        if compress or path.endswith(".gz"):
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError as e:
        log("캐시 쓰기 실패", path, e)


_sec_gate = threading.Lock()
_sec_last = [0.0]


def _sec_throttle():
    """SEC 는 초당 10회 미만을 권장."""
    with _sec_gate:
        gap = time.time() - _sec_last[0]
        if gap < 0.16:
            time.sleep(0.16 - gap)
        _sec_last[0] = time.time()


def http_get(url, ua=SEC_UA, timeout=45, tries=3, throttle=False):
    last = None
    for i in range(tries):
        if throttle:
            _sec_throttle()
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": ua,
                "Accept": "application/json,text/plain,*/*",
                "Accept-Encoding": "gzip",
                "Accept-Language": "en-US,en;q=0.9",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 401, 403, 404, 451):
                break
            time.sleep(0.8 * (i + 1))
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            last = e
            time.sleep(0.8 * (i + 1))
    if isinstance(last, urllib.error.HTTPError):
        raise ToolError(502, "외부 데이터 응답 오류 HTTP %s (%s)" % (last.code, url))
    raise ToolError(504, "외부 데이터 요청 실패 (%s) %s" % (last, url))


# ----------------------------------------------------------------------------
# 미국 금리 (FRED — 미 재무부 국채금리 / 연준 기준금리 목표범위)
# ----------------------------------------------------------------------------
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s"
RATE_SERIES = ("DGS1", "DGS2", "DGS10", "DFEDTARU", "DFEDTARL")
RATES_TTL = 6 * 3600
_rates_lock = threading.Lock()


def _fred_csv(tag):
    """FRED CSV 한 계열 → {날짜: 값}

    FRED(fredgraph)는 브라우저형 User-Agent 를 붙이면 응답이 멈추는 경우가 있어
    헤더 없이 요청한다.
    """
    last = None
    for i in range(3):
        try:
            req = urllib.request.Request(FRED_CSV % tag)
            with urllib.request.urlopen(req, timeout=35) as r:
                raw = r.read().decode("utf-8", "replace")
            out = {}
            for line in raw.splitlines()[1:]:
                p = line.strip().split(",")
                if len(p) < 2:
                    continue
                d, v = p[0], p[1].strip()
                if not v or v == ".":
                    continue
                try:
                    out[d] = float(v)
                except ValueError:
                    pass
            if out:
                return out
            last = "빈 응답"
        except Exception as e:                      # URLError, timeout, HTTP 오류
            last = e
            time.sleep(0.6 * (i + 1))
    raise ToolError(504, "FRED 금리 조회 실패 (%s) %s" % (last, tag))


def _on_or_before(series, d, back=10):
    cur = d
    for _ in range(back):
        if cur in series:
            return series[cur]
        cur = (datetime.strptime(cur, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    return None


def _r2(v):
    return None if v is None else round(float(v), 2)


def build_rates(force=False):
    """기준금리·1년물·10년물(참고 2년물) 추이를 FRED 실제 값으로 만든다."""
    path = os.path.join(CACHE_DIR, "rates.json")
    if not force:
        cached = _read_cache(path, RATES_TTL)
        if cached and cached.get("kpi"):
            return cached
    with _rates_lock:
        if not force:
            cached = _read_cache(path, RATES_TTL)
            if cached and cached.get("kpi"):
                return cached
        try:
            s = {t: _fred_csv(t) for t in RATE_SERIES}
        except ToolError:
            # FRED 에 닿지 못할 때(오프라인· egress 차단)는 같은 코드로 받아 둔 기본 시드로 응답한다.
            seed = os.path.join(BASE_DIR, "rates.json")
            if os.path.isfile(seed):
                with open(seed, encoding="utf-8") as f:
                    return json.load(f)
            raise
        days = sorted(s["DGS10"].keys())
        last_day = days[-1]
        ff_days = sorted(s["DFEDTARU"].keys())
        ff_day = ff_days[-1]

        def row(d):
            return {"date": d,
                    "ffLo": _r2(_on_or_before(s["DFEDTARL"], d)),
                    "ffHi": _r2(_on_or_before(s["DFEDTARU"], d)),
                    "y1": _r2(_on_or_before(s["DGS1"], d)),
                    "y2": _r2(_on_or_before(s["DGS2"], d)),
                    "y10": _r2(_on_or_before(s["DGS10"], d))}

        annual = []
        for yr in range(int(last_day[:4]) - 5, int(last_day[:4]) + 1):
            cand = [d for d in days if d[:4] == str(yr)]
            if not cand:
                continue
            r = row(cand[-1])
            r["label"] = str(yr)
            r["ytd"] = (yr == int(last_day[:4]))
            annual.append(r)

        monthly = []
        y0, m0 = int(last_day[:4]), int(last_day[5:7])
        months = []
        for k in range(13):
            y, m = y0, m0 - k
            while m <= 0:
                m += 12
                y -= 1
            months.append("%04d-%02d" % (y, m))
        for mo in reversed(months):
            cand = [d for d in days if d[:7] == mo]
            if not cand:
                continue
            r = row(cand[-1])
            r["label"] = mo
            r["mtd"] = (mo == last_day[:7])
            monthly.append(r)

        weekly, by_week = [], {}
        start = (datetime.strptime(last_day, "%Y-%m-%d") - timedelta(days=5 * 365 + 5)).strftime("%Y-%m-%d")
        for d in days:
            if d < start:
                continue
            by_week[datetime.strptime(d, "%Y-%m-%d").strftime("%G-%V")] = d
        for wk in sorted(by_week):
            r = row(by_week[wk])
            weekly.append([r["date"], r["ffHi"], r["y1"], r["y10"], r["y2"]])

        one_year_ago = (datetime.strptime(last_day, "%Y-%m-%d") - timedelta(days=370)).strftime("%Y-%m-%d")
        daily = []
        for d in days:
            if d < one_year_ago:
                continue
            r = row(d)
            daily.append([r["date"], r["ffHi"], r["y1"], r["y10"], r["y2"]])

        k = row(last_day)
        kf = row(ff_day)
        data = {"src": "FRED · 미 재무부(국채) / 연준(기준금리)",
                "asOf": last_day, "asOfFF": ff_day,
                "kpi": {"date": last_day, "ffLo": kf["ffLo"], "ffHi": kf["ffHi"],
                        "y1": k["y1"], "y2": k["y2"], "y10": k["y10"]},
                "annual": annual, "monthly": monthly,
                "weekly": weekly, "daily": daily,
                "built": datetime.now().strftime("%Y-%m-%d %H:%M")}
        _write_cache(path, data)
        return data


# ----------------------------------------------------------------------------
# 프랑스·유로존 금리 (ECB 정책금리 + Banque de France 프랑스 국채 TEC)
#   · 정책금리 : FRED ECBDFR(예금금리) · ECBMRRFR(주요 재융자금리) — ECB 원자료
#   · 국채금리 : Banque de France Webstat FM 의 프랑스 국채 상수만기금리(TEC) 1·2·10년
#     (FM.D.FR.EUR.FR2.BB.FRMOYTEC1/2/10.HSTA)
# ----------------------------------------------------------------------------
BDF_FM_CSV = "https://webstat.banque-france.fr/export/csv/fr/catalogue/fm"
TEC_SERIES = {"FM.D.FR.EUR.FR2.BB.FRMOYTEC1.HSTA": "y1",
              "FM.D.FR.EUR.FR2.BB.FRMOYTEC2.HSTA": "y2",
              "FM.D.FR.EUR.FR2.BB.FRMOYTEC10.HSTA": "y10"}
RATES_FR_TTL = 12 * 3600
_rates_fr_lock = threading.Lock()
_fr_bg = {"running": False}
FR_SRC = "ECB(정책금리) · Banque de France(프랑스 국채 TEC 1·2·10년)"
FR_META = {"title": "프랑스·유로존 금리",
           "pol": "ECB 예금금리 (Deposit Facility Rate)",
           "polShort": "ECB 예금금리",
           "polNote": "ECB 정책금리",
           "y1": "프랑스 1년물 (TEC 1년·BTF)",
           "y10": "프랑스 10년물 (TEC 10년·OAT)"}


def _bdf_tec():
    """Banque de France Webstat FM CSV(약 54MB)를 스트리밍으로 읽어 TEC 1·2·10년만 남긴다."""
    req = urllib.request.Request(BDF_FM_CSV)
    out = {v: {} for v in TEC_SERIES.values()}
    with urllib.request.urlopen(req, timeout=240) as r:
        text = io.TextIOWrapper(r, encoding="utf-8-sig", newline="")
        rd = csv.reader(text, delimiter=";")
        hdr = next(rd)
        ki, ti, vi = hdr.index("series_key"), hdr.index("time_period_start"), hdr.index("obs_value")
        for row in rd:
            k = row[ki]
            if k not in TEC_SERIES:
                continue
            v = row[vi].strip()
            if not v:
                continue
            try:
                out[TEC_SERIES[k]][row[ti]] = float(v.replace(",", "."))
            except ValueError:
                pass
    if not out["y10"]:
        raise ToolError(502, "Banque de France 프랑스 국채금리 데이터가 비어 있습니다")
    return out


def build_rates_fr(force=False):
    """프랑스 국채(TEC)·ECB 정책금리 추이 — build_rates()와 같은 구조로 돌려준다.

    54MB CSV 를 매번 받아 오므로, 요청은 저장된 스냅샷으로 바로 응답하고
    실제 갱신은 핸들러가 띄우는 배경 스레드에서 한다.
    """
    path = os.path.join(CACHE_DIR, "rates-fr.json")
    seed_path = os.path.join(BASE_DIR, "rates-fr.json")
    if not force:
        cached = _read_cache(path, RATES_FR_TTL)
        if cached and cached.get("kpi"):
            return cached
        if os.path.isfile(seed_path):
            try:
                with open(seed_path, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                pass
    with _rates_fr_lock:
        if not force:
            cached = _read_cache(path, RATES_FR_TTL)
            if cached and cached.get("kpi"):
                return cached
        try:
            ff = _fred_csv("ECBDFR")
            mro = _fred_csv("ECBMRRFR")
            s = _bdf_tec()
        except Exception:
            # 오프라인·차단·시간 초과 → 같은 코드로 받아 둔 기본 스냅샷으로 응답한다.
            if os.path.isfile(seed_path):
                with open(seed_path, encoding="utf-8") as f:
                    return json.load(f)
            raise
        days = sorted(s["y10"])
        last_day = days[-1]

        def row(d):
            return {"date": d,
                    "ff": _r2(_on_or_before(ff, d)),
                    "mro": _r2(_on_or_before(mro, d)),
                    "y1": _r2(_on_or_before(s["y1"], d)),
                    "y2": _r2(_on_or_before(s["y2"], d)),
                    "y10": _r2(_on_or_before(s["y10"], d))}

        annual = []
        for yr in range(int(last_day[:4]) - 5, int(last_day[:4]) + 1):
            cand = [d for d in days if d[:4] == str(yr)]
            if not cand:
                continue
            r = row(cand[-1])
            r["label"] = str(yr)
            r["ytd"] = (yr == int(last_day[:4]))
            annual.append(r)

        monthly = []
        y0, m0 = int(last_day[:4]), int(last_day[5:7])
        months = []
        for k in range(13):
            y, m = y0, m0 - k
            while m <= 0:
                m += 12
                y -= 1
            months.append("%04d-%02d" % (y, m))
        for mo in reversed(months):
            cand = [d for d in days if d[:7] == mo]
            if not cand:
                continue
            r = row(cand[-1])
            r["label"] = mo
            r["mtd"] = (mo == last_day[:7])
            monthly.append(r)

        weekly, by_week = [], {}
        start = (datetime.strptime(last_day, "%Y-%m-%d") - timedelta(days=5 * 365 + 8)).strftime("%Y-%m-%d")
        for d in days:
            if d < start:
                continue
            by_week[datetime.strptime(d, "%Y-%m-%d").strftime("%G-%V")] = d
        for wk in sorted(by_week):
            r = row(by_week[wk])
            weekly.append([r["date"], r["ff"], r["y1"], r["y10"], r["y2"]])

        one_year_ago = (datetime.strptime(last_day, "%Y-%m-%d") - timedelta(days=370)).strftime("%Y-%m-%d")
        daily = []
        for d in days:
            if d < one_year_ago:
                continue
            r = row(d)
            daily.append([r["date"], r["ff"], r["y1"], r["y10"], r["y2"]])

        k = row(last_day)
        data = {"src": FR_SRC, "market": "FR", "meta": FR_META,
                "asOf": last_day, "asOfFF": max(ff) if ff else last_day,
                "kpi": {"date": last_day, "ff": k["ff"], "mro": k["mro"],
                        "y1": k["y1"], "y2": k["y2"], "y10": k["y10"]},
                "annual": annual, "monthly": monthly,
                "weekly": weekly, "daily": daily,
                "built": datetime.now().strftime("%Y-%m-%d %H:%M")}
        _write_cache(path, data)
        return data


def _rates_fr_background():
    """첫 요청을 54MB 다운로드로 붙잡지 않도록 배경에서 한 번만 갱신한다."""
    with _rates_fr_lock:
        if _fr_bg["running"]:
            return
        _fr_bg["running"] = True

    def run():
        try:
            build_rates_fr(force=True)
            log("프랑스 금리 갱신 완료")
        except Exception as e:
            log("프랑스 금리 갱신 실패", str(e)[:200])
        finally:
            _fr_bg["running"] = False

    threading.Thread(target=run, daemon=True).start()


# ----------------------------------------------------------------------------
# 상장사 목록 (SEC company_tickers.json)
# ----------------------------------------------------------------------------
class TickerIndex(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = None          # [{'t','name','cik','up'}]
        self.by_ticker = {}
        self.loaded_at = 0

    def ensure(self, force=False):
        with self.lock:
            if self.rows is not None and not force:
                return
            path = os.path.join(CACHE_DIR, "company_tickers.json")
            data = None if force else _read_cache(path, TTL_TICKERS)
            if data is None:
                log("SEC 상장사 목록 내려받는 중…")
                raw = http_get(TICKERS_URL, throttle=True)
                data = json.loads(raw.decode("utf-8"))
                _write_cache(path, data)
                log("상장사 목록 %d건 저장" % len(data))
            rows = []
            by = {}
            for v in data.values():
                try:
                    t = str(v["ticker"]).strip().upper()
                    cik = int(v["cik_str"])
                    name = str(v["title"]).strip()
                except (KeyError, TypeError, ValueError):
                    continue
                if not t:
                    continue
                row = {"t": t, "name": name, "cik": cik, "up": name.upper()}
                rows.append(row)
                by.setdefault(t, row)
            self.rows = rows
            self.by_ticker = by
            self.loaded_at = time.time()

    def lookup(self, ticker):
        self.ensure()
        return self.by_ticker.get(ticker.strip().upper())

    def search(self, q, limit=12):
        self.ensure()
        q = (q or "").strip().upper()
        if not q:
            return []
        exact, tpre, npre, nsub, tsub = [], [], [], [], []
        for r in self.rows:
            t, up = r["t"], r["up"]
            if t == q:
                exact.append(r)
            elif t.startswith(q):
                tpre.append(r)
            elif up.startswith(q):
                npre.append(r)
            elif q in up:
                nsub.append(r)
            elif q in t:
                tsub.append(r)
        out = []
        seen = set()
        for bucket in (exact, tpre, npre, nsub, tsub):
            for r in bucket:
                if r["t"] in seen:
                    continue
                seen.add(r["t"])
                out.append(r)
                if len(out) >= limit:
                    return out
        return out

    def count(self):
        self.ensure()
        return len(self.rows)


TICKERS = TickerIndex()


# ----------------------------------------------------------------------------
# 원격 원장
# ----------------------------------------------------------------------------
def get_facts(cik):
    path = os.path.join(FACTS_DIR, "CIK%010d.json.gz" % cik)
    data = _read_cache(path, TTL_FACTS)
    if data is not None:
        return data
    log("companyfacts 내려받는 중 CIK%010d…" % cik)
    raw = http_get(FACTS_URL % cik, throttle=True)
    data = json.loads(raw.decode("utf-8"))
    _write_cache(path, data, compress=True)
    return data


def get_submissions(cik):
    path = os.path.join(CACHE_DIR, "sub", "CIK%010d.json.gz" % cik)
    data = _read_cache(path, TTL_SUBMISSIONS)
    if data is not None:
        return data
    try:
        raw = http_get(SUBMISSIONS_URL % cik, throttle=True)
        data = json.loads(raw.decode("utf-8"))
        data = {k: data.get(k) for k in ("name", "sicDescription", "fiscalYearEnd", "exchanges", "tickers", "category")}
        _write_cache(path, data, compress=True)
        return data
    except ToolError as e:
        log("submissions 실패(무시)", e.message)
        return {}


# ----------------------------------------------------------------------------
# Yahoo Finance
# ----------------------------------------------------------------------------
def _yahoo_chart(symbol, rng, interval, want_splits=False):
    path = "?range=%s&interval=%s%s" % (rng, interval, "&events=split" if want_splits else "")
    raw = None
    last = None
    for srv in ("query1", "query2"):
        url = "https://%s.finance.yahoo.com/v8/finance/chart/%s%s" % (srv, urllib.parse.quote(symbol), path)
        try:
            raw = http_get(url, ua=BROWSER_UA, tries=3)
            break
        except ToolError as e:
            last = e
            log("Yahoo %s 실패, 다음 서버로 재시도" % srv)
    if raw is None:
        raise last or ToolError(502, "Yahoo Finance 응답 없음")
    j = json.loads(raw.decode("utf-8"))
    res = (j.get("chart") or {}).get("result")
    if not res:
        err = (j.get("chart") or {}).get("error") or {}
        raise ToolError(502, "Yahoo Finance 응답 없음 (%s)" % (err.get("description") or symbol))
    res = res[0]
    ts = res.get("timestamp") or []
    closes = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    out = []
    for t, c in zip(ts, closes):
        if c is None:
            continue
        try:
            d = datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OSError):
            continue
        out.append([d, round(float(c), 2)])
    meta = res.get("meta") or {}
    splits = []
    ev = (res.get("events") or {}).get("splits") or {}
    for s in ev.values():
        try:
            sd = datetime.fromtimestamp(int(s["date"]), timezone.utc).strftime("%Y-%m-%d")
            splits.append([sd, float(s["numerator"]), float(s["denominator"])])
        except (KeyError, ValueError, TypeError):
            continue
    splits.sort()
    return {"points": out, "meta": meta, "splits": splits}


def get_prices(symbol):
    w = _yahoo_chart(symbol, "5y", "1wk", want_splits=True)
    try:
        d = _yahoo_chart(symbol, "1y", "1d")
    except ToolError:
        d = {"points": w["points"][-60:], "meta": w["meta"], "splits": []}
    if not w["points"]:
        raise ToolError(502, "Yahoo Finance 주가 데이터가 비어 있습니다 (%s)" % symbol)
    return {"px5": w["points"], "px1": d["points"], "splits": w["splits"], "meta": w["meta"]}


def get_fx(cur):
    """1 단위 cur → USD 환율 (Yahoo {CUR}USD=X)."""
    if not cur or cur == "USD":
        return 1.0
    path = os.path.join(CACHE_DIR, "fx", "%s.json" % cur)
    cached = _read_cache(path, 6 * 3600)
    if cached and cached.get("rate"):
        return cached["rate"]
    try:
        r = _yahoo_chart(cur + "USD=X", "5d", "1d")
        rate = (r.get("meta") or {}).get("regularMarketPrice")
        if not rate:
            pts = r.get("points") or []
            rate = pts[-1][1] if pts else None
    except ToolError:
        rate = None
    if not rate:
        raise ToolError(502, "%s 통화로 공시된 재무를 달러로 환산할 환율을 가져오지 못했습니다." % cur)
    _write_cache(path, {"rate": rate}, compress=True)
    return float(rate)


MONEY_KEYS = ("rev", "cogs", "gp", "op", "opex", "other", "pretax", "tax",
              "ni", "ocf", "capex", "fcf")


def convert_currency(fy, ttm, fx):
    """외화 공시값을 USD 로 환산(현재 환율)."""
    if fx == 1.0:
        return
    for r in fy:
        for k in MONEY_KEYS:
            if r.get(k) is not None:
                r[k] = round(r[k] * fx)
        for it in (r.get("opexItems") or []):
            it["v"] = round(it["v"] * fx)
        if r.get("eps") is not None:
            r["eps"] = round(r["eps"] * fx, 4)
    for t in ttm:
        if t.get("eps") is not None:
            t["eps"] = round(t["eps"] * fx, 4)
        if t.get("revPS") is not None:
            t["revPS"] = round(t["revPS"] * fx, 4)
        if t.get("epsEx") is not None:
            t["epsEx"] = round(t["epsEx"] * fx, 4)


# ----------------------------------------------------------------------------
# XBRL 원장 해석
# ----------------------------------------------------------------------------
ANNUAL_FORMS = ("10-K", "10-KT", "20-F", "40-F")
PERIOD_FORMS = ANNUAL_FORMS + ("10-Q", "10-QT", "6-K")

# 태그 폴백 체인: 앞에서부터 값이 있는 것을 사용. 두 번째 값은 단위 종류(kind).
CHAINS_US = {
    "rev": [
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "money"),
        ("RevenueFromContractWithCustomerIncludingAssessedTax", "money"),
        ("Revenues", "money"),
        ("SalesRevenueNet", "money"),
        ("SalesRevenueGoodsNet", "money"),
        ("RevenuesNetOfInterestExpense", "money"),
        ("RegulatedAndUnregulatedOperatingRevenue", "money"),
        ("InterestAndDividendIncomeOperating", "money"),
        ("RealEstateRevenueNet", "money"),
        ("OilAndGasRevenue", "money"),
        ("HealthCareOrganizationRevenue", "money"),
        ("SalesRevenueServicesNet", "money"),
    ],
    "cogs": [
        ("CostOfRevenue", "money"),
        ("CostOfGoodsAndServicesSold", "money"),
        ("CostOfGoodsSold", "money"),
        ("CostOfServices", "money"),
        ("CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization", "money"),
    ],
    "gp": [("GrossProfit", "money")],
    "rnd": [("ResearchAndDevelopmentExpense", "money")],
    "sm": [("SellingAndMarketingExpense", "money"), ("MarketingExpense", "money")],
    "ga": [("GeneralAndAdministrativeExpense", "money")],
    "sga": [("SellingGeneralAndAdministrativeExpense", "money")],
    "op": [("OperatingIncomeLoss", "money")],
    "other": [
        ("NonoperatingIncomeExpense", "money"),
        ("OtherNonoperatingIncomeExpense", "money"),
    ],
    "pretax": [
        ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", "money"),
        ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments", "money"),
        ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic", "money"),
    ],
    "tax": [
        ("IncomeTaxExpenseBenefit", "money"),
        ("IncomeTaxExpenseBenefitContinuingOperations", "money"),
    ],
    "ni": [
        ("NetIncomeLoss", "money"),
        ("ProfitLoss", "money"),
        ("NetIncomeLossAvailableToCommonStockholdersBasic", "money"),
    ],
    "ocf": [
        ("NetCashProvidedByUsedInOperatingActivities", "money"),
        ("NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "money"),
    ],
    "capex": [
        ("PaymentsToAcquirePropertyPlantAndEquipment", "money"),
        ("PaymentsToAcquireProductiveAssets", "money"),
        ("PaymentsForCapitalImprovements", "money"),
        ("PaymentsToAcquireOtherPropertyPlantAndEquipment", "money"),
        ("PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets", "money"),
    ],
    "eps": [
        ("EarningsPerShareDiluted", "eps"),
        ("EarningsPerShareBasicAndDiluted", "eps"),
        ("EarningsPerShareBasic", "eps"),
    ],
    "shares": [
        ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares"),
        ("WeightedAverageNumberOfSharesOutstandingBasic", "shares"),
    ],
}

# IFRS(20-F/40-F 외국기업) 태그
CHAINS_IFRS = {
    "rev": [
        ("Revenue", "money"),
        ("RevenueFromContractsWithCustomers", "money"),
        ("RevenueFromSaleOfGoods", "money"),
        ("RevenueFromRenderingOfServices", "money"),
        ("RevenueAndOtherIncome", "money"),
    ],
    "cogs": [
        ("CostOfSales", "money"),
        ("CostOfGoodsAndServicesSold", "money"),
    ],
    "gp": [("GrossProfit", "money")],
    "rnd": [("ResearchAndDevelopmentExpense", "money")],
    "sm": [
        ("SalesAndMarketingExpense", "money"),
        ("SellingAndMarketingExpense", "money"),
        ("MarketingExpense", "money"),
        ("DistributionCosts", "money"),
    ],
    "ga": [
        ("GeneralAndAdministrativeExpense", "money"),
        ("AdministrativeExpense", "money"),
    ],
    "sga": [("SellingGeneralAndAdministrativeExpense", "money")],
    "op": [
        ("ProfitLossFromOperatingActivities", "money"),
        ("OperatingProfitLoss", "money"),
    ],
    "other": [
        ("OtherOperatingIncomeExpense", "money"),
        ("FinanceIncome", "money"),
    ],
    "pretax": [("ProfitLossBeforeTax", "money"), ("AccountingProfit", "money")],
    "tax": [
        ("IncomeTaxExpenseContinuingOperations", "money"),
        ("IncomeTaxExpense", "money"),
    ],
    "ni": [
        ("ProfitLoss", "money"),
        ("ProfitLossAttributableToOwnersOfParent", "money"),
    ],
    "ocf": [
        ("CashFlowsFromUsedInOperatingActivities", "money"),
        ("CashFlowsFromUsedInOperatingActivitiesBeforeIncomeTax", "money"),
    ],
    "capex": [
        ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "money"),
        ("AcquisitionOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "money"),
        ("PurchaseOfPropertyPlantAndEquipment", "money"),
    ],
    "eps": [
        ("EarningsPerShareBasicAndDiluted", "eps"),
        ("DilutedEarningsLossPerShare", "eps"),
        ("BasicEarningsLossPerShare", "eps"),
        ("EarningsPerShareDiluted", "eps"),
        ("EarningsPerShareBasic", "eps"),
    ],
    "shares": [
        ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares"),
        ("WeightedAverageNumberOfSharesOutstandingBasicAndDiluted", "shares"),
        ("WeightedAverageShares", "shares"),
        ("AdjustedWeightedAverageShares", "shares"),
    ],
}

CHAINS = CHAINS_US  # 하위 호환


def _days(start, end):
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return None


def _form_ok(form, forms):
    if not form:
        return True
    f = form.upper()
    return any(f == x or f.startswith(x + "/") for x in forms)


class FactSet(object):
    """companyfacts JSON 을 태그별 (start,end) 최신 공시값 사전으로 변환."""

    def __init__(self, raw):
        facts = (raw or {}).get("facts") or {}
        if facts.get("us-gaap"):
            self.taxonomy = "us-gaap"
        elif facts.get("ifrs-full"):
            self.taxonomy = "ifrs-full"
        else:
            self.taxonomy = "us-gaap"
        self.gaap = facts.get(self.taxonomy) or {}
        self.dei = facts.get("dei") or {}
        self.chains = CHAINS_IFRS if self.taxonomy == "ifrs-full" else CHAINS_US
        self._cur = None
        self._series = {}
        self._annual = {}
        self._lock = threading.Lock()

    def currency(self):
        """공시 통화: USD 가 있으면 USD, 아니면 첫 화폐 단위."""
        if self._cur is not None:
            return self._cur
        probe = ("Revenue", "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                 "NetIncomeLoss", "ProfitLoss", "CostOfSales", "CostOfRevenue")
        units = []
        for tag in probe:
            node = self.gaap.get(tag) or {}
            for u in (node.get("units") or {}):
                if u not in ("shares", "pure") and u not in units:
                    units.append(u)
        if "USD" in units:
            self._cur = "USD"
        elif units:
            self._cur = units[0]
        else:
            self._cur = "USD"
        return self._cur

    def unit(self, kind):
        if kind == "shares":
            return "shares"
        cur = self.currency()
        return cur if kind == "money" else cur + "/shares"

    def series(self, tag, unit="USD"):
        """(start,end) -> [[val, filed, form], ...] 공시별 후보 목록."""
        key = (tag, unit)
        got = self._series.get(key)
        if got is not None:
            return got
        node = self.gaap.get(tag) or {}
        arr = (node.get("units") or {}).get(unit) or []
        m = {}
        for x in arr:
            if "end" not in x or "val" not in x:
                continue
            try:
                val = float(x["val"])
            except (TypeError, ValueError):
                continue
            k = (x.get("start"), x["end"])
            filed = x.get("filed") or ""
            form = x.get("form") or ""
            lst = m.get(k)
            if lst is None:
                m[k] = [[val, filed, form]]
            else:
                for e in lst:
                    if e[1] == filed and e[2] == form and e[0] == val:
                        break
                else:
                    lst.append([val, filed, form])
        self._series[key] = m
        return m

    def best(self, cands, forms=None):
        """후보 목록에서 (form 조건을 만족하는) 가장 최근 공시값."""
        best = None
        for val, filed, form in cands:
            if forms is not None and not _form_ok(form, forms):
                continue
            if best is None or filed > best[1]:
                best = (val, filed)
        return best

    def annual(self, tag, unit="USD"):
        """연간(약 1년) 10-K 값: end -> {val, filed}"""
        key = (tag, unit)
        got = self._annual.get(key)
        if got is not None:
            return got
        out = {}
        for (s, e), cands in self.series(tag, unit).items():
            if not s:
                continue
            d = _days(s, e)
            if d is None or not (340 <= d <= 380):
                continue
            b = self.best(cands, ANNUAL_FORMS)
            if b is None:
                continue
            cur = out.get(e)
            if cur is None or b[1] > cur["filed"]:
                out[e] = {"val": b[0], "filed": b[1]}
        self._annual[key] = out
        return out

    def annual_forms(self):
        """연간 공시 양식(10-K / 20-F 등) 집합."""
        if getattr(self, "_forms", None) is not None:
            return self._forms
        forms = set()
        for tag in ("Revenues", "Revenue", "NetIncomeLoss", "ProfitLoss",
                    "EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"):
            node = self.gaap.get(tag) or {}
            for u in ("USD", "shares", self.unit("eps")):
                for x in ((node.get("units") or {}).get(u) or []):
                    f = x.get("form") or ""
                    if f:
                        forms.add(f)
                    if len(forms) > 12:
                        break
        self._forms = forms
        return forms

    def is_foreign(self):
        return any(f.upper().startswith(("20-F", "40-F")) for f in self.annual_forms())

    def dei_value(self, tag, unit="shares"):
        node = self.dei.get(tag) or {}
        arr = (node.get("units") or {}).get(unit) or []
        best = None
        for x in arr:
            if "val" not in x:
                continue
            if best is None or (x.get("end") or "") > (best.get("end") or ""):
                best = x
        return best

    def dei_recent(self, tag, not_before, unit="shares"):
        """not_before(YYYY-MM-DD) 이후 시점의 dei 값만 사용."""
        v = self.dei_value(tag, unit)
        if not v:
            return None
        if (v.get("end") or "") < not_before:
            return None
        return v


def discover_annual_ends(fs):
    """여러 태그의 연간 결산일을 모아 5개년 윈도우의 후보를 만든다."""
    votes = {}
    probes = [
        ("EarningsPerShareDiluted", "eps"),
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "money"),
        ("Revenues", "money"),
        ("Revenue", "money"),
        ("NetIncomeLoss", "money"),
        ("ProfitLoss", "money"),
        ("NetCashProvidedByUsedInOperatingActivities", "money"),
        ("CashFlowsFromUsedInOperatingActivities", "money"),
        ("OperatingIncomeLoss", "money"),
        ("ProfitLossFromOperatingActivities", "money"),
    ]
    for tag, kind in probes:
        for e in fs.annual(tag, fs.unit(kind)):
            votes[e] = votes.get(e, 0) + 1
    merged = []
    for e in sorted(votes):
        if merged:
            try:
                gap = (date.fromisoformat(e) - date.fromisoformat(merged[-1])).days
            except ValueError:
                gap = 99
            if gap <= 6:
                if votes[e] > votes[merged[-1]]:
                    merged[-1] = e
                continue
        merged.append(e)
    return merged


def pick_annual(fs, chain, end, tol=8):
    """결산일 end 에 가장 가까운 연간 값을 체인 순서대로 찾는다."""
    try:
        de = date.fromisoformat(end)
    except ValueError:
        return None, None
    for tag, kind in chain:
        am = fs.annual(tag, fs.unit(kind))
        if not am:
            continue
        best = None
        for e2, v in am.items():
            try:
                gap = abs((date.fromisoformat(e2) - de).days)
            except ValueError:
                continue
            if gap <= tol and (best is None or gap < best[0]):
                best = (gap, v)
        if best:
            return best[1]["val"], best[1]["filed"]
    return None, None


def split_factor(splits, after_filed):
    """공시일 이후 발생한 액면분할만큼 과거 주당지표를 현재 기준으로 환산."""
    f = 1.0
    if not splits or not after_filed:
        return f
    for sd, num, den in splits:
        if sd > after_filed and den:
            f *= num / den
    return f


def _r(v, nd=0):
    return None if v is None else round(v, nd)


# ----------------------------------------------------------------------------
# 연간 5개년
# ----------------------------------------------------------------------------
def build_annual(fs, splits):
    ends = discover_annual_ends(fs)
    if not ends:
        raise ToolError(422, "10-K 연간 재무제표(XBRL)를 찾지 못했습니다. 이 종목은 미국 상장 운영회사가 아닐 수 있습니다.")

    rows = []
    for end in ends[-9:]:
        rev, rev_filed = pick_annual(fs, fs.chains["rev"], end)
        op, _ = pick_annual(fs, fs.chains["op"], end)
        ni, ni_filed = pick_annual(fs, fs.chains["ni"], end)
        if rev is None and op is None and ni is None:
            continue
        rows.append({"end": end, "rev": rev, "revFiled": rev_filed, "op": op, "ni": ni})
    if not rows:
        raise ToolError(422, "10-K 매출·영업이익 값을 찾지 못했습니다.")

    rows = rows[-MAX_FY:]
    latest_end = rows[-1]["end"]
    try:
        dei_floor = (date.fromisoformat(latest_end) - timedelta(days=450)).isoformat()
    except ValueError:
        dei_floor = "1900-01-01"
    for r in rows:
        end = r["end"]
        cogs, _ = pick_annual(fs, fs.chains["cogs"], end)
        gp, _ = pick_annual(fs, fs.chains["gp"], end)
        rnd, _ = pick_annual(fs, fs.chains["rnd"], end)
        sm, _ = pick_annual(fs, fs.chains["sm"], end)
        ga, _ = pick_annual(fs, fs.chains["ga"], end)
        sga, _ = pick_annual(fs, fs.chains["sga"], end)
        other, _ = pick_annual(fs, fs.chains["other"], end)
        pretax, _ = pick_annual(fs, fs.chains["pretax"], end)
        tax, _ = pick_annual(fs, fs.chains["tax"], end)
        ocf, _ = pick_annual(fs, fs.chains["ocf"], end)
        capex, _ = pick_annual(fs, fs.chains["capex"], end)
        eps, eps_filed = pick_annual(fs, fs.chains["eps"], end)
        shares, sh_filed = pick_annual(fs, fs.chains["shares"], end)

        rev, op, ni = r["rev"], r["op"], r["ni"]

        if gp is None and cogs is not None and rev is not None:
            gp = rev - cogs
        if gp is None and rev is not None and op is not None:
            gp = op                     # 매출원가 미공시(금융업 등)
        if op is None:
            if pretax is not None:
                op = pretax
            elif ni is not None:
                op = ni + (tax or 0)
        if pretax is None:
            if op is not None and other is not None:
                pretax = op + other
            elif ni is not None:
                pretax = ni + (tax or 0)
        if ni is None and pretax is not None:
            ni = pretax - (tax or 0)
        if other is None and pretax is not None and op is not None:
            other = pretax - op
        if cogs is None and rev is not None and gp is not None:
            cogs = rev - gp
        opex = (gp - op) if (gp is not None and op is not None) else None

        items = []
        for nm, v in (("R&D", rnd), ("S&M", sm), ("G&A", ga)):
            if v is not None:
                items.append({"n": nm, "v": _r(v)})
        if not items and sga is not None:
            items.append({"n": "SG&A", "v": _r(sga)})

        if shares is None and ni is not None and eps not in (None, 0):
            shares = ni / eps
        if shares is None:
            dv = fs.dei_recent("EntityCommonStockSharesOutstanding", dei_floor)
            if dv:
                shares = dv["val"]
                sh_filed = dv.get("filed") or dv.get("end") or ""
        if eps is None and ni is not None and shares not in (None, 0):
            eps = ni / shares
            eps_filed = ni_filed or ""

        f_eps = split_factor(splits, eps_filed or "")
        f_sh = split_factor(splits, sh_filed or "")
        eps_adj = eps / f_eps if eps is not None else None
        shares_adj = (shares * f_sh) if shares is not None else None

        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None
        r.update({
            "rev": _r(rev),
            "cogs": _r(cogs),
            "gp": _r(gp),
            "op": _r(op),
            "opex": _r(opex),
            "other": _r(other),
            "pretax": _r(pretax),
            "tax": _r(tax),
            "ni": _r(ni),
            "ocf": _r(ocf),
            "capex": _r(capex),
            "fcf": _r(fcf),
            "eps": _r(eps_adj, 4),
            "shares": _r(shares_adj),
            "opexItems": items,
            "fcfCo": None,
            "finLease": None,
            "fcfRatio": _r(fcf / rev * 100, 2) if (fcf is not None and rev) else None,
        })
        r.pop("revFiled", None)

    label_fmt = _label_formatter(rows)
    for r in rows:
        r["label"] = label_fmt(r["end"])
    out = []
    for r in rows:
        out.append({
            "label": r["label"], "end": r["end"],
            "rev": r["rev"], "cogs": r["cogs"], "gp": r["gp"], "op": r["op"], "opex": r["opex"],
            "other": r["other"], "pretax": r["pretax"], "tax": r["tax"], "ni": r["ni"],
            "ocf": r["ocf"], "capex": r["capex"], "fcf": r["fcf"], "eps": r["eps"],
            "shares": r["shares"], "opexItems": r["opexItems"], "fcfCo": None,
            "finLease": None, "fcfRatio": r["fcfRatio"],
        })
    return out


def _label_formatter(rows):
    """6월 결산이면 FY26, 12월 결산이면 2026 처럼 표기."""
    months = []
    for r in rows:
        try:
            months.append(int(r["end"][5:7]))
        except (ValueError, IndexError):
            pass
    common = max(set(months), key=months.count) if months else 12

    def fmt(end):
        y = end[:4]
        if common == 12:
            return y
        yy = int(y) % 100
        return "FY%02d" % yy
    return fmt


# ----------------------------------------------------------------------------
# 분기 TTM (공시일 기준 계단식)
# ----------------------------------------------------------------------------
def ttm_rows(fs, tag, unit, min_days=20):
    series = fs.series(tag, unit)
    ytd = {}
    for (s, e), cands in series.items():
        if not s:
            continue
        d = _days(s, e)
        if d is None or d < min_days or d > 400:
            continue
        b = fs.best(cands, PERIOD_FORMS)
        if b is None:
            continue
        ytd[(s, e)] = {"val": b[0], "filed": b[1], "days": d, "start": s, "end": e}
    if not ytd:
        return []

    by_end = {}
    for (s, e), v in ytd.items():
        cur = by_end.get(e)
        if cur is None or v["days"] > cur["days"]:
            by_end[e] = v

    ann = fs.annual(tag, unit)
    ann_ends = sorted(ann)

    out = []
    for e in sorted(by_end):
        cur = by_end[e]
        D = cur["days"]
        if D >= 340:
            out.append({"end": e, "filed": cur["filed"], "val": cur["val"]})
            continue
        try:
            de = date.fromisoformat(e)
        except ValueError:
            continue
        target = de - timedelta(days=365)
        best = None
        for (s2, e2), v2 in ytd.items():
            if abs(v2["days"] - D) > 12:
                continue
            try:
                gap = abs((date.fromisoformat(e2) - target).days)
            except ValueError:
                continue
            if gap <= 21 and (best is None or gap < best[0]):
                best = (gap, v2)
        if best is None:
            continue
        prev = best[1]
        prior = [a for a in ann_ends if a <= cur["start"]]
        if not prior:
            continue
        base = ann[prior[-1]]
        val = base["val"] + cur["val"] - prev["val"]
        filed = max(base["filed"] or "", cur["filed"] or "", prev["filed"] or "")
        out.append({"end": e, "filed": filed, "val": val})
    return out


def _best_rows(fs, chain, fn):
    """체인 중 가장 최근 분기까지 값이 있는 태그를 고른다(태그 전환 대응)."""
    best = (None, None, [], "")
    for tag, kind in chain:
        rows = fn(fs, tag, fs.unit(kind))
        if not rows:
            continue
        last = max(r["end"] for r in rows)
        if last > best[3]:
            best = (tag, fs.unit(kind), rows, last)
    return best[0], best[1], best[2]


def ttm_merge(fs, chain):
    """체인의 모든 태그에서 분기 TTM 값을 모아 end→값 사전을 만든다.

    앞 태그 우선. 하나의 태그만 골라 쓰면 태그 전환기나 빈 분기가 구멍으로 남는데,
    FCF 비율처럼 현금흐름표·매출을 같이 녹여야 하는 계산에서 그 구멍을 메운다.
    """
    out = {}
    for tag, kind in chain:
        for r in ttm_rows(fs, tag, fs.unit(kind)):
            if r["end"] not in out:
                out[r["end"]] = r["val"]
    return out


def build_ttm(fs, splits, fy, shares_fallback):
    cutoff = (date.today() - timedelta(days=365 * TTM_YEARS)).isoformat()

    _, _, rev_rows = _best_rows(fs, fs.chains["rev"], ttm_rows)
    _, _, sh_rows = _best_rows(fs, fs.chains["shares"], ttm_rows)
    _, _, ni_rows = _best_rows(fs, fs.chains["ni"], ttm_rows)
    _, _, eps_rows = _best_rows(fs, fs.chains["eps"], ttm_rows)
    ocf_map = ttm_merge(fs, fs.chains["ocf"])
    cap_map = ttm_merge(fs, fs.chains["capex"])
    fcf_rev_map = ttm_merge(fs, fs.chains["rev"])

    if not eps_rows and ni_rows and sh_rows:
        # EPS 태그가 없는 기업(예: ABNB)은 순이익 ÷ 희석주식수로 대체
        sh_by_end = {r["end"]: r for r in sh_rows}
        derived = []
        for r in ni_rows:
            sh = sh_by_end.get(r["end"])
            if sh and sh["val"]:
                derived.append({"end": r["end"],
                                "filed": max(r["filed"] or "", sh["filed"] or ""),
                                "val": r["val"] / sh["val"]})
        eps_rows = derived

    if not eps_rows or not rev_rows:
        return []

    eps_map = {r["end"]: r for r in eps_rows}
    rev_map = {r["end"]: r for r in rev_rows}
    sh_map = {r["end"]: r for r in sh_rows}
    ni_map = {r["end"]: r for r in ni_rows}

    fallback_shares = None
    for r in reversed(fy):
        if r.get("shares"):
            fallback_shares = r["shares"]
            break
    if not fallback_shares:
        fallback_shares = shares_fallback

    out = []
    for end in sorted(set(eps_map) & set(rev_map)):
        if end < cutoff:
            continue
        er, rr = eps_map[end], rev_map[end]
        eps, rev = er["val"], rr["val"]
        filed = max(er["filed"] or "", rr["filed"] or "")
        shr = None
        nr = ni_map.get(end)
        if nr is not None and eps not in (None, 0):
            shr = nr["val"] / eps
        if shr is None and sh_map.get(end):
            shr = sh_map[end]["val"]
            filed = max(filed, sh_map[end]["filed"] or "")
        if shr is None:
            shr = fallback_shares
        if not shr or not rev:
            continue
        f = split_factor(splits, filed)
        eps_a = eps / f
        shr_a = shr * f
        revps = rev / shr_a if shr_a else None
        if revps is None or revps <= 0:
            continue
        ocf, cap = ocf_map.get(end), cap_map.get(end)
        rev_fcf = fcf_rev_map.get(end) or rev
        fcf_ratio = None
        # CapEx 태그가 없는 기업(은행 등)은 FCF 자체가 성립하지 않는다 — 0으로 메우면
        # OCF를 그대로 FCF처럼 보여 주게 되므로 비워 둔다(연간 표의 FCF 규칙과 동일).
        if ocf is not None and rev_fcf and cap is not None:
            fcf_ratio = round((ocf - cap) / rev_fcf * 100, 2)
        out.append({
            "end": end, "filed": filed,
            "eps": round(eps_a, 4),
            "revPS": round(revps, 4),
            "epsEx": None,
            "fcfRatio": fcf_ratio,
        })
    return out


def attach_ttm_fcf(fs, ttm):
    """이미 만들어진 분기 TTM 행에 FCF 비율(OCF−CapEx ÷ 매출 %)만 덧붙인다(내장 종목 보강용)."""
    if not ttm:
        return
    ocf_map = ttm_merge(fs, fs.chains["ocf"])
    cap_map = ttm_merge(fs, fs.chains["capex"])
    rev_map = ttm_merge(fs, fs.chains["rev"])
    for t in ttm:
        end = t.get("end")
        o, r, c = ocf_map.get(end), rev_map.get(end), cap_map.get(end)
        # CapEx가 없으면 FCF 비율도 없다(은행 등) — OCF를 FCF로 둔갑시키지 않는다.
        if o is None or not r or c is None:
            continue
        t["fcfRatio"] = round((o - c) / r * 100, 2)


# ----------------------------------------------------------------------------
# 밸류에이션 시계열
# ----------------------------------------------------------------------------
def _interp(points, d):
    """points: [(date_str, value)] 오름차순. 회계연도 말 값 선형보간(양끝 고정)."""
    if not points:
        return None
    if d <= points[0][0]:
        return points[0][1]
    if d >= points[-1][0]:
        return points[-1][1]
    keys = [p[0] for p in points]
    i = bisect.bisect_left(keys, d)
    if i <= 0:
        return points[0][1]
    a, b = points[i - 1], points[i]
    try:
        ta = date.fromisoformat(a[0]).toordinal()
        tb = date.fromisoformat(b[0]).toordinal()
        td = date.fromisoformat(d).toordinal()
    except ValueError:
        return a[1]
    if tb == ta:
        return b[1]
    t = (td - ta) / float(tb - ta)
    return a[1] + (b[1] - a[1]) * t


PER_MIN, PER_MAX = 0.05, 20000.0


def _safe_mult(v, lo=PER_MIN, hi=PER_MAX):
    if v is None:
        return None
    if v != v or v <= lo or v >= hi:
        return None
    return round(v, 3)


def build_v5(px5, ann_points):
    eps_pts = [(p[0], p[1]) for p in ann_points if p[1] is not None and p[1] > 0]
    ps_pts = [(p[0], p[2]) for p in ann_points if p[2] is not None and p[2] > 0]
    eps_pts.sort()
    ps_pts.sort()
    out = []
    for d, p in px5:
        e = _interp(eps_pts, d) if eps_pts else None
        r = _interp(ps_pts, d) if ps_pts else None
        out.append([
            _safe_mult(p / e) if (e and e > 0 and p) else None,
            _safe_mult(p / r) if (r and r > 0 and p) else None,
        ])
    return out


def build_v1(px1, ttm):
    pts = sorted([t for t in ttm if t.get("filed")], key=lambda t: t["filed"])
    if not pts:
        return [[None, None, None] for _ in px1]
    fileds = [t["filed"] for t in pts]
    out = []
    for d, p in px1:
        i = bisect.bisect_right(fileds, d) - 1
        if i < 0:
            out.append([None, None, None])
            continue
        t = pts[i]
        e, r = t.get("eps"), t.get("revPS")
        ex = t.get("epsEx")
        out.append([
            _safe_mult(p / e) if (e and e > 0 and p) else None,
            _safe_mult(p / r) if (r and r > 0 and p) else None,
            _safe_mult(p / ex) if (ex and ex > 0 and p) else None,
        ])
    return out


# ----------------------------------------------------------------------------
# 회사 데이터 조립
# ----------------------------------------------------------------------------
BUILTIN = {}
_builtin_lock = threading.Lock()


def load_builtin():
    """index.html 에 내장된 5개 기업 데이터(부문 매출 등 보강값)를 읽는다."""
    global BUILTIN
    with _builtin_lock:
        if BUILTIN:
            return BUILTIN
        path = os.path.join(BASE_DIR, "index.html")
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return BUILTIN
        m = re.search(r'<script id="fvdata" type="application/json">(.*?)</script>', text, re.S)
        if not m:
            return BUILTIN
        try:
            data = json.loads(m.group(1))
        except ValueError:
            return BUILTIN
        BUILTIN = data.get("c") or {}
        return BUILTIN


def _fye_text(fy_end):
    if not fy_end or len(fy_end) < 4:
        return "결산월 미확인"
    try:
        m = int(fy_end[:2])
    except ValueError:
        return "결산월 미확인"
    return "%d월 결산" % m


def _safe_ticker(t):
    return re.sub(r"[^A-Z0-9.\-]", "", (t or "").upper())[:12]


# 내장 종목 별칭 — RMS·HERMES·에르메스 로도 RMS.PA 가 열리게 한다.
ALIASES = {
    "RMS": "RMS.PA", "RMSPA": "RMS.PA", "RMS.PA": "RMS.PA",
    "HERMES": "RMS.PA", "HERMÈS": "RMS.PA", "HERMESPA": "RMS.PA",
    "에르메스": "RMS.PA", "에르메스인터내셔널": "RMS.PA",
}


def resolve_alias(ticker):
    t = (ticker or "").strip().upper()
    if not t:
        return t, None
    if t in ALIASES:
        return ALIASES[t], ALIASES[t] if ALIASES[t] != t else None
    flat = re.sub(r"[\s.]", "", t)
    for k, v in ALIASES.items():
        if re.sub(r"[\s.]", "", k) == flat:
            return v, v if v != t else None
    return t, None


def builtin_search(q, limit=10):
    """내장 종목(티커·이름·별칭)을 /api/tickers 결과 앞에 붙일 목록으로 돌려준다."""
    up = (q or "").strip().upper()
    if not up:
        return []
    flat = re.sub(r"[\s.]", "", up)
    ranked = []
    for t, c in (load_builtin() or {}).items():
        name = str(c.get("name") or "")
        short = str(c.get("short") or "")
        alias = str(c.get("alias") or "")
        hay = " ".join([t, name, short, alias]).upper()
        if up == t or up in [a.strip().upper() for a in alias.split(",") if a.strip()]:
            rank = 0
        elif t.startswith(up) or short.upper() == up:
            rank = 1
        elif up in hay:
            rank = 2
        elif flat and flat in re.sub(r"[\s.]", "", hay):
            rank = 3
        else:
            continue
        ranked.append((rank, t, {"t": t, "name": name or t, "cik": c.get("cik")}))
    ranked.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in ranked[:limit]]


_company_locks = {}
_company_guard = threading.Lock()


def _company_lock(t):
    with _company_guard:
        lk = _company_locks.get(t)
        if lk is None:
            lk = threading.Lock()
            _company_locks[t] = lk
        return lk


def build_company(ticker, force=False, refresh_prices=False):
    ticker, aliased = resolve_alias(ticker)
    ticker = ticker.strip().upper()
    if not ticker:
        raise ToolError(400, "티커를 입력하세요.")
    key = ticker.replace("/", "_")
    path = os.path.join(COMPANY_DIR, key + ".json.gz")

    if not force and not refresh_prices:
        cached = _read_cache(path, TTL_COMPANY)
        if cached is not None:
            cached["cached"] = True
            return cached

    with _company_lock(ticker):
        if not force and not refresh_prices:
            cached = _read_cache(path, TTL_COMPANY)
            if cached is not None:
                cached["cached"] = True
                return cached

        t0 = time.time()
        warnings = []
        row = TICKERS.lookup(ticker)
        builtin = load_builtin().get(ticker)
        if row:
            cik = row["cik"]
            sec_name = row["name"]
        elif builtin:
            cik = None
            sec_name = builtin.get("name") or ticker
        else:
            raise ToolError(404, "미국 상장사 목록에서 '%s' 티커를 찾을 수 없습니다." % ticker)

        subs = get_submissions(cik) if cik else {}
        prices = get_prices(ticker)
        splits = prices.get("splits") or []

        if builtin:
            company = _from_builtin(builtin, prices, subs, warnings)
        else:
            facts = get_facts(cik)
            company = _from_facts(ticker, sec_name, cik, facts, prices, subs, warnings)

        company["ticker"] = ticker
        company["cached"] = False
        company["builtin"] = bool(builtin)
        company["warnings"] = warnings
        company["ms"] = int((time.time() - t0) * 1000)
        _write_cache(path, company, compress=True)
        log("조회 완료 %s (%dms, %d개년)" % (ticker, company["ms"], len(company.get("fy") or [])))
        return company


def _from_facts(ticker, sec_name, cik, facts, prices, subs, warnings):
    fs = FactSet(facts)
    fy = build_annual(fs, prices.get("splits") or [])
    if len(fy) < 2:
        raise ToolError(422, "SEC 10-K/20-F XBRL 연간 데이터가 2개 회계연도 미만이라 5개년 표를 만들 수 없습니다.")

    name = facts.get("entityName") or sec_name
    name = _title_case(name)

    shares_fallback = None
    for r in reversed(fy):
        if r.get("shares"):
            shares_fallback = r["shares"]
            break

    ttm = build_ttm(fs, prices.get("splits") or [], fy, shares_fallback)

    cur_unit = fs.currency()
    fx = 1.0
    if cur_unit != "USD":
        fx = get_fx(cur_unit)
        convert_currency(fy, ttm, fx)
        warnings.append("%s(으)로 공시된 재무를 현재 환율(1 %s = %.4f USD)로 환산해 표시합니다."
                        % (cur_unit, cur_unit, fx))

    ann_points = []
    for r in fy:
        revps = None
        if r.get("rev") and r.get("shares"):
            revps = r["rev"] / r["shares"]
        ann_points.append((r["end"], r.get("eps"), revps))

    px5 = prices["px5"]
    px1 = prices["px1"]
    v5 = build_v5(px5, ann_points)
    v1 = build_v1(px1, ttm)

    if not any(x[1] is not None for x in v5):
        warnings.append("5년 PER/PSR 계산에 필요한 연간 EPS·주당매출 값이 부족해 일부 구간이 비어 있습니다.")
    if not ttm:
        warnings.append("분기 TTM 값을 만들지 못해 1년 차트의 PER·PSR 이 표시되지 않습니다.")
    if fs.is_foreign():
        warnings.append("외국기업 공시(20-F/40-F)라 주당지표가 보통주 1주 기준입니다. ADR 1주가 보통주 여러 주에 해당하면 PER·PSR이 실제와 다를 수 있습니다.")

    industry = (subs or {}).get("sicDescription") or "SEC EDGAR"
    fye = _fye_text((subs or {}).get("fiscalYearEnd")) if (subs or {}).get("fiscalYearEnd") else "결산월 미확인"
    if fye == "결산월 미확인":
        try:
            m = int(fy[-1]["end"][5:7])
            fye = "%d월 결산" % m
        except (ValueError, IndexError):
            pass

    has_gp = any(r.get("cogs") for r in fy)

    company = {
        "name": name,
        "short": name,
        "fye": fye,
        "cik": "%010d" % cik,
        "industry": industry,
        "segSrc": "10-K 부문별 매출 미공시 · 총매출 단일 시작",
        "note": "",
        "fy": fy,
        "seg": {},
        "px5": px5,
        "px1": px1,
        "v5": v5,
        "v1": v1,
        "ttm": ttm,
        "hasCogs": bool(has_gp),
        "currency": cur_unit,
        "fx": fx,
        "taxonomy": fs.taxonomy,
        "source": "SEC EDGAR companyfacts(XBRL) 10-K·10-Q + Yahoo Finance",
    }
    return company


def _title_case(s):
    if not s:
        return ""
    if s.isupper():
        small = {"and", "of", "the", "for", "a", "an", "in", "on", "at", "to", "by"}
        words = []
        for i, w in enumerate(s.title().split(" ")):
            lw = w.lower()
            words.append(lw if (i and lw in small) else w)
        return " ".join(words)
    return s


def _from_builtin(b, prices, subs, warnings):
    """내장 기업: 부문 매출·주석 보강값은 그대로, 주가·밸류에이션만 최신화."""
    company = json.loads(json.dumps(b))     # deep copy
    fy = company.get("fy") or []
    splits = prices.get("splits") or []

    ann_points = []
    for r in fy:
        revps = None
        if r.get("rev") and r.get("shares"):
            revps = r["rev"] / r["shares"]
        elif r.get("rev") and r.get("eps") and r.get("ni"):
            sh = r["ni"] / r["eps"]
            revps = r["rev"] / sh if sh else None
        ann_points.append((r["end"], r.get("eps"), revps))

    px5 = prices["px5"]
    px1 = prices["px1"]
    company["px5"] = px5
    company["px1"] = px1
    company["v5"] = build_v5(px5, ann_points)
    ttm = company.get("ttm") or []
    if ttm and any("fcfRatio" not in t for t in ttm):
        try:
            cik = re.sub(r"[^0-9]", "", str(company.get("cik") or ""))
            facts = get_facts(int(cik)) if cik else None
            if facts:
                attach_ttm_fcf(FactSet(facts), ttm)
        except Exception as e:
            log("내장 종목 TTM FCF 계산 실패", company.get("ticker"), e)
    company["v1"] = build_v1(px1, ttm)
    return company


# ----------------------------------------------------------------------------
# 기차게임 3D — 머리잡기 온라인 PvP WebSocket (RFC 6455 · 표준 라이브러리만)
#   GET /train3d/ws + Upgrade: websocket → 같은 ThreadingHTTPServer 포트에서 처리
#
#   클라이언트 → 서버 (JSON 텍스트 프레임)
#     {type:quick_match, name, train}           대기 중인 1명과 자동 매칭
#     {type:create_room, room, name, train}     방 코드(4~6자리 영문/숫자)로 대기
#     {type:join_room, room, name, train}       방 코드로 1:1 입장
#     {type:state, x, z, y, heading, speed, train, jumping, fuel, from, to, t}
#                                               위치·높이 동기화(약 15~20Hz)
#     {type:rematch}                            재대결 요청(양쪽 모두 보내면 다음 라운드)
#     {type:leave} / {type:ping, t}
#   서버 → 클라이언트
#     hello · queued · room_created · matched · state(p=1|2) · bounce · match_result ·
#     rematch_wait · rematch_request · round_start · opponent_left · left · error · pong
#
#   서버 판정: 두 기차의 수평(XZ) 거리 ≤ HJ_HIT_RADIUS 이면 y(높이)를 비교한다.
#     · |y1-y2| ≥ HJ_TIE_MARGIN → 더 높은 기차 승리, 아래 기차 즉사(match_result 브로드캐스트)
#     · |y1-y2| < HJ_TIE_MARGIN → 동률 튕겨나감(bounce 브로드캐스트 + 재판정 쿨다운)
# ----------------------------------------------------------------------------
TRAIN3D_WS_PATH = "/train3d/ws"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX_PAYLOAD = 8192          # 클라이언트 프레임 최대 크기(방어)
WS_IDLE_PING_SEC = 20.0        # 무소식이면 ping
WS_IDLE_CLOSE_SEC = 45.0       # 이 시간 넘게 아무 것도 없으면 연결 정리
HJ_STATE_TIMEOUT = 6.0         # 진행 중인 라운드에서 이 시간(초) 넘게 상태가 끊기면 이탈로 간주
HJ_IDLE_PING_SEC = 12.0        # 유휴 연결에 ping 을 보내는 간격(초)
HJ_IDLE_DEAD_SEC = 35.0        # 유휴 연결에 데이터·pong 이 이만큼 없으면 정리(초)
HJ_HIT_RADIUS = 10.0           # 머리잡기 수평(XZ) 충돌 반경 (클라이언트와 동일 상수)
HJ_TIE_MARGIN = 1.2            # 높이 차이가 이보다 작으면 동률 → 튕겨나감
HJ_BOUNCE_COOLDOWN = 1.4       # 튕김 직후 재판정 금지(초)
HJ_ROOM_MAX = 400              # 동시 방 수 상한
HJ_COURSE_MAX_HOPS = 5

# 매칭 코스: 같은 노선에서 3~4정거장 떨어져 마주 보는 두 기차.
# p1 = 먼저 들어온 플레이어, p2 = 상대. from→to 로 향하는 방향이 서로 정면이다.
HJ_COURSES = [
    {"name": "2호선", "p1": {"from": "서울대입구", "to": "봉천", "t": 0.45}, "p2": {"from": "신대방", "to": "신림", "t": 0.45}},
    {"name": "1호선", "p1": {"from": "시청", "to": "종각", "t": 0.45}, "p2": {"from": "동대문", "to": "종로5가", "t": 0.45}},
    {"name": "3호선", "p1": {"from": "신사", "to": "잠원", "t": 0.45}, "p2": {"from": "교대", "to": "고속터미널", "t": 0.45}},
    {"name": "4호선", "p1": {"from": "삼각지", "to": "신용산", "t": 0.45}, "p2": {"from": "동작", "to": "이촌", "t": 0.45}},
    {"name": "4호선", "p1": {"from": "서울", "to": "숙대입구", "t": 0.45}, "p2": {"from": "이촌", "to": "신용산", "t": 0.45}},
    {"name": "5호선", "p1": {"from": "여의도", "to": "신길", "t": 0.45}, "p2": {"from": "영등포구청", "to": "영등포시장", "t": 0.45}},
    {"name": "9호선", "p1": {"from": "국회의사당", "to": "여의도", "t": 0.45}, "p2": {"from": "노량진", "to": "샛강", "t": 0.45}},
    {"name": "7호선", "p1": {"from": "면목", "to": "사가정", "t": 0.45}, "p2": {"from": "중곡", "to": "용마산", "t": 0.45}},
    {"name": "8호선", "p1": {"from": "잠실", "to": "몽촌토성", "t": 0.45}, "p2": {"from": "천호", "to": "강동구청", "t": 0.45}},
    {"name": "1호선", "p1": {"from": "신도림", "to": "영등포", "t": 0.45}, "p2": {"from": "노량진", "to": "대방", "t": 0.45}},
]


def _ws_frame(opcode, payload=b""):
    """서버 → 클라이언트 프레임(마스킹 없음, FIN=1)."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    n = len(payload)
    head = bytearray([0x80 | (opcode & 0x0F)])
    if n < 126:
        head.append(n)
    elif n < 65536:
        head.append(126)
        head.extend(struct.pack("!H", n))
    else:
        head.append(127)
        head.extend(struct.pack("!Q", n))
    return bytes(head) + payload


class WSProtocolError(Exception):
    def __init__(self, code, reason=""):
        Exception.__init__(self, reason or str(code))
        self.code = code


class WSReader(object):
    """RFC 6455 클라이언트 프레임 리더. 소켓 타임아웃은 "아직 데이터 없음"으로 돌려준다."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = bytearray()
        self.eof = False

    def pump(self, timeout=0.5):
        """소켓에서 새 바이트를 버퍼로 읽는다. 타임아웃이면 0, EOF면 -1."""
        try:
            self.sock.settimeout(timeout)
            data = self.sock.recv(4096)
        except socket.timeout:
            return 0
        if not data:
            self.eof = True
            return -1
        self.buf.extend(data)
        return len(data)

    def try_parse(self):
        """버퍼에 완전한 프레임이 있으면 (fin, opcode, payload), 없으면 None."""
        b = self.buf
        if len(b) < 2:
            return None
        b0 = b[0]
        b1 = b[1]
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        ln = b1 & 0x7F
        pos = 2
        if ln == 126:
            if len(b) < 4:
                return None
            ln = struct.unpack("!H", bytes(b[2:4]))[0]
            pos = 4
        elif ln == 127:
            if len(b) < 10:
                return None
            ln = struct.unpack("!Q", bytes(b[2:10]))[0]
            pos = 10
        if ln > WS_MAX_PAYLOAD:
            raise WSProtocolError(1009, "frame too big")
        if masked:
            if len(b) < pos + 4:
                return None
            mask = bytes(b[pos:pos + 4])
            pos += 4
        if len(b) < pos + ln:
            return None
        payload = bytes(b[pos:pos + ln])
        del b[:pos + ln]
        if masked and ln:
            payload = bytes(payload[i] ^ mask[i & 3] for i in range(ln))
        return fin, opcode, payload


def _hj_num(v, lo, hi, default=0.0):
    """숫자만 받고 범위로 자른다(NaN·inf·문자열 방어)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    if f < lo:
        return lo
    if f > hi:
        return hi
    return f


def _hj_state(msg):
    """클라이언트 state 메시지를 안전한 값만 남겨 정리한다."""
    tr = msg.get("train")
    train = "srt" if tr == "srt" else "ktx"
    fr = str(msg.get("from") or "")[:30]
    to = str(msg.get("to") or "")[:30]
    return {
        "x": round(_hj_num(msg.get("x"), -4000.0, 4000.0), 2),
        "z": round(_hj_num(msg.get("z"), -4000.0, 4000.0), 2),
        "y": round(_hj_num(msg.get("y"), -5.0, 80.0), 2),
        "heading": round(_hj_num(msg.get("heading"), -100.0, 100.0), 3),
        "speed": round(_hj_num(msg.get("speed"), -400.0, 400.0), 1),
        "train": train,
        "jumping": bool(msg.get("jumping")),
        "fuel": round(_hj_num(msg.get("fuel"), 0.0, 200.0), 1),
        "from": fr,
        "to": to,
        "t": round(_hj_num(msg.get("t"), 0.0, 1.0), 4),
    }


class Train3DClient(object):
    """WebSocket 접속 1개. send() 는 어느 스레드에서 불러도 잠금으로 직렬화된다."""

    def __init__(self, handler, cid):
        self.handler = handler
        self.id = cid
        self.send_lock = threading.Lock()
        self.alive = True
        self.room = None
        self.seat = 0            # 방 좌석 1 또는 2
        self.name = "기차"
        self.train = "ktx"
        self.state = None
        self.last_state_at = 0.0
        self.last_relay_at = 0.0
        self.last_msg_at = time.time()
        self.ping_sent_at = 0.0
        self.connected_at = time.time()
        self.wins = 0
        self.losses = 0

    def send_json(self, obj):
        try:
            text = json.dumps(obj, ensure_ascii=False)
        except Exception:
            return False
        return self.send_raw(_ws_frame(0x1, text.encode("utf-8")))

    def send_raw(self, frame):
        with self.send_lock:
            if not self.alive:
                return False
            try:
                self.handler.wfile.write(frame)
                return True
            except Exception:
                self.alive = False
                return False

    def send_close(self, code=1000):
        try:
            self.send_raw(_ws_frame(0x8, struct.pack("!H", code)))
        except Exception:
            pass


class Train3DRoom(object):
    def __init__(self, code, kind):
        self.code = code
        self.kind = kind          # 'quick' | 'code'
        self.clients = {}         # seat(1|2) -> Train3DClient
        self.started = False
        self.round = 0
        self.course = None
        self.result = None        # 마지막 라운드 판정 결과(딕셔너리)
        self.cd_until = 0.0
        self.rematch = set()
        self.created = time.time()
        self.started_at = 0.0


def _hj_code_ok(code):
    return bool(re.match(r"^[A-Z0-9]{4,6}$", code))


class Train3DHub(object):
    """머리잡기 매칭·방·판정 총괄. 모든 상태 변경은 self.lock 안에서 한다."""

    def __init__(self):
        self.lock = threading.RLock()
        self.rooms = {}
        self.queue = []
        self.clients = {}
        self.janitor_started = False
        self.next_id = 1
        self.matches = 0
        self.results = 0
        self.bounces = 0
        self.watchdog_kicks = 0

    # ---- 접속
    def new_client(self, handler):
        with self.lock:
            cid = self.next_id
            self.next_id += 1
        c = Train3DClient(handler, cid)
        with self.lock:
            self.clients[cid] = c
        self._ensure_janitor()
        c.send_json({"type": "hello", "id": cid, "protocol": 1, "game": "train3d-headjump"})
        return c

    def disconnect(self, client):
        with self.lock:
            self.clients.pop(client.id, None)
            self._leave_locked(client, notify_client=False, reason="disconnect")
        client.alive = False

    # ---- 감시 스레드: 진행 중 라운드 상태 타임아웃 + 유휴 ping/pong 정리
    def _ensure_janitor(self):
        with self.lock:
            if self.janitor_started:
                return
            self.janitor_started = True
        t = threading.Thread(target=self._janitor_loop, name="train3d-ws-janitor", daemon=True)
        t.start()

    def _janitor_loop(self):
        while True:
            time.sleep(1.0)
            try:
                self.janitor_tick()
            except Exception:
                traceback.print_exc()

    def janitor_tick(self, now=None):
        """Render 앞단 프록시가 클라이언트 close 프레임을 늦게 넘겨도 이탈을 빨리 알아챈다."""
        now = now or time.time()
        dead = []
        with self.lock:
            for cid, c in list(self.clients.items()):
                if not c.alive:
                    self.clients.pop(cid, None)
                    continue
                room = c.room
                if room is not None and room.started and room.result is None:
                    base = max(c.last_msg_at, room.started_at)
                    if now - base > HJ_STATE_TIMEOUT:
                        dead.append((c, 1001, "state timeout"))
                        continue
                idle = now - c.last_msg_at
                if idle > HJ_IDLE_DEAD_SEC:
                    dead.append((c, 1001, "idle timeout"))
                elif idle > HJ_IDLE_PING_SEC and now - c.ping_sent_at > HJ_IDLE_PING_SEC:
                    c.ping_sent_at = now
                    c.send_raw(_ws_frame(0x9, b"pk"))
            for c, code, reason in dead:
                self.watchdog_kicks += 1
                self.clients.pop(c.id, None)
                try:
                    c.send_close(code)
                except Exception:
                    pass
                c.alive = False
                self._leave_locked(c, notify_client=False, reason=reason)
        return len(dead)

    # ---- 메시지 처리
    def handle(self, client, msg):
        if not isinstance(msg, dict):
            client.send_json({"type": "error", "code": "bad_message", "message": "JSON 객체가 필요합니다."})
            return
        t = msg.get("type")
        if t == "quick_match":
            self._quick_match(client, msg)
        elif t == "create_room":
            self._create_room(client, msg)
        elif t == "join_room":
            self._join_room(client, msg)
        elif t == "state":
            self._state(client, msg)
        elif t == "rematch":
            self._rematch(client)
        elif t == "leave":
            with self.lock:
                self._leave_locked(client, notify_client=True)
        elif t == "ping":
            client.send_json({"type": "pong", "t": msg.get("t")})
        elif t == "cancel":
            with self.lock:
                self._leave_locked(client, notify_client=True)
        else:
            client.send_json({"type": "error", "code": "unknown_type", "message": "알 수 없는 메시지입니다."})

    def _profile(self, client, msg):
        nm = str(msg.get("name") or "").strip()[:16]
        if nm:
            client.name = nm
        tr = msg.get("train")
        if tr in ("ktx", "srt"):
            client.train = tr

    def _new_code(self):
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        for _ in range(50):
            code = "".join(random.choice(alphabet) for _ in range(6))
            if code not in self.rooms:
                return code
        return "".join(random.choice(alphabet) for _ in range(6))

    def _quick_match(self, client, msg):
        with self.lock:
            self._profile(client, msg)
            self._leave_locked(client, notify_client=False)
            partner = None
            while self.queue:
                c = self.queue.pop(0)
                if c is client:
                    continue
                if c.alive and c.room is None:
                    partner = c
                    break
            if partner is None:
                self.queue.append(client)
                client.send_json({"type": "queued", "waiting": len(self.queue), "message": "상대를 찾는 중…"})
                return
            if len(self.rooms) >= HJ_ROOM_MAX:
                self.queue.insert(0, partner)
                client.send_json({"type": "error", "code": "busy", "message": "지금은 대기 인원이 많습니다. 잠시 후 다시 시도해 주세요."})
                return
            code = self._new_code()
            room = Train3DRoom(code, "quick")
            room.clients[1] = partner
            room.clients[2] = client
            partner.room = room
            partner.seat = 1
            client.room = room
            client.seat = 2
            self.rooms[code] = room
            self._start_round(room, "matched")

    def _create_room(self, client, msg):
        with self.lock:
            self._profile(client, msg)
            raw = str(msg.get("room") or "").strip().upper()
            code = raw if raw else self._new_code()
            if not _hj_code_ok(code):
                client.send_json({"type": "error", "code": "invalid_code", "message": "방 코드는 영문·숫자 4~6자리여야 합니다."})
                return
            if code in self.rooms:
                client.send_json({"type": "error", "code": "room_exists", "message": "이미 같은 코드의 방이 있습니다. 다른 코드를 쓰거나 참여하기를 눌러 주세요."})
                return
            if len(self.rooms) >= HJ_ROOM_MAX:
                client.send_json({"type": "error", "code": "busy", "message": "지금은 방을 만들 수 없습니다. 잠시 후 다시 시도해 주세요."})
                return
            self._leave_locked(client, notify_client=False)
            room = Train3DRoom(code, "code")
            room.clients[1] = client
            client.room = room
            client.seat = 1
            self.rooms[code] = room
            client.send_json({"type": "room_created", "room": code, "you": 1,
                              "message": "방이 만들어졌습니다. 친구에게 코드를 알려 주세요."})

    def _join_room(self, client, msg):
        with self.lock:
            self._profile(client, msg)
            code = str(msg.get("room") or "").strip().upper()
            if not _hj_code_ok(code):
                client.send_json({"type": "error", "code": "invalid_code", "message": "방 코드는 영문·숫자 4~6자리여야 합니다."})
                return
            room = self.rooms.get(code)
            if room is None:
                client.send_json({"type": "error", "code": "room_not_found", "message": "그 코드의 방이 없습니다. 코드를 확인해 주세요."})
                return
            if room.started or len(room.clients) >= 2:
                client.send_json({"type": "error", "code": "room_full", "message": "이미 대결 중이거나 꽉 찬 방입니다."})
                return
            self._leave_locked(client, notify_client=False)
            seat = 2 if 1 in room.clients else 1
            room.clients[seat] = client
            client.room = room
            client.seat = seat
            self._start_round(room, "matched")

    def _start_round(self, room, kind):
        """새 라운드를 시작하고 양쪽에 matched/round_start를 보낸다."""
        room.round += 1
        room.started = True
        room.started_at = time.time()
        room.result = None
        room.cd_until = time.time() + 0.8   # 시작 직후 오판정 방지
        room.rematch = set()
        room.course = HJ_COURSES[random.randrange(len(HJ_COURSES))]
        self.matches += 1
        for seat in (1, 2):
            c = room.clients.get(seat)
            if c is None:
                continue
            c.state = None
            c.last_msg_at = time.time()
            opp = room.clients.get(3 - seat)
            c.send_json({
                "type": kind,
                "room": room.code,
                "round": room.round,
                "you": seat,
                "opponent": {"name": opp.name if opp else "?", "train": opp.train if opp else "ktx"},
                "course": room.course.get("name"),
                "start": room.course["p%d" % seat],
                "starts": {"1": room.course["p1"], "2": room.course["p2"]},
                "hitRadius": HJ_HIT_RADIUS,
                "tieMargin": HJ_TIE_MARGIN,
            })

    def _state(self, client, msg):
        with self.lock:
            room = client.room
            if room is None or not room.started:
                return
            now = time.time()
            if now - client.last_relay_at < 0.012:   # 폭주 방어(최대 ~80Hz)
                return
            client.last_relay_at = now
            st = _hj_state(msg)
            client.state = st
            client.last_state_at = now
            opp = room.clients.get(3 - client.seat)
            if opp is None:
                return
            out = {"type": "state", "p": client.seat}
            out.update(st)
            opp.send_json(out)
            # ---- 서버 판정 : 수평 거리 안이면 높이(y) 비교
            if room.result is not None or now < room.cd_until:
                return
            c1 = room.clients.get(1)
            c2 = room.clients.get(2)
            if c1 is None or c2 is None or c1.state is None or c2.state is None:
                return
            s1, s2 = c1.state, c2.state
            dist = math.hypot(s1["x"] - s2["x"], s1["z"] - s2["z"])
            if dist > HJ_HIT_RADIUS:
                return
            dy = s1["y"] - s2["y"]
            if abs(dy) < HJ_TIE_MARGIN:
                room.cd_until = now + HJ_BOUNCE_COOLDOWN
                self.bounces += 1
                ev = {"type": "bounce", "room": room.code, "round": room.round, "dist": round(dist, 2),
                      "y": {"1": s1["y"], "2": s2["y"]}, "cooldown": HJ_BOUNCE_COOLDOWN,
                      "message": "높이 차이가 거의 없어 튕겨났습니다!"}
                c1.send_json(ev)
                c2.send_json(ev)
                return
            winner = 1 if dy > 0 else 2
            loser = 3 - winner
            room.result = {"winner": winner, "loser": loser, "reason": "headjump",
                           "y": {"1": s1["y"], "2": s2["y"]}, "dist": round(dist, 2), "round": room.round}
            self.results += 1
            if room.clients[winner] is not None:
                room.clients[winner].wins += 1
            if room.clients[loser] is not None:
                room.clients[loser].losses += 1
            ev = {"type": "match_result", "room": room.code, "round": room.round,
                  "winner": winner, "loser": loser, "reason": "headjump",
                  "y": {"1": s1["y"], "2": s2["y"]}, "dist": round(dist, 2)}
            c1.send_json(ev)
            c2.send_json(ev)

    def _rematch(self, client):
        with self.lock:
            room = client.room
            if room is None or not room.started:
                return
            if room.result is None:
                client.send_json({"type": "error", "code": "round_running", "message": "라운드가 아직 진행 중입니다."})
                return
            if len(room.clients) < 2:
                client.send_json({"type": "opponent_left", "message": "상대가 없습니다."})
                return
            room.rematch.add(client.seat)
            if len(room.rematch) >= 2:
                self._start_round(room, "round_start")
                return
            client.send_json({"type": "rematch_wait", "message": "상대의 재대결 수락을 기다리는 중…"})
            opp = room.clients.get(3 - client.seat)
            if opp is not None:
                opp.send_json({"type": "rematch_request", "message": "상대가 재대결을 신청했습니다."})

    def _leave_locked(self, client, notify_client=True, reason="leave"):
        try:
            self.queue.remove(client)
        except ValueError:
            pass
        room = client.room
        seat = client.seat
        client.room = None
        client.seat = 0
        client.state = None
        if room is None:
            if notify_client:
                client.send_json({"type": "left"})
            return
        room.clients.pop(seat, None)
        room.rematch.discard(seat)
        # 남은 상대에게 알리고 방을 정리한다
        for s, oc in list(room.clients.items()):
            if oc is not None and oc is not client:
                oc.send_json({"type": "opponent_left", "message": "상대가 방을 나갔습니다."})
                oc.room = None
                oc.seat = 0
                oc.state = None
        room.clients.clear()
        room.started = False
        room.result = None
        self.rooms.pop(room.code, None)
        if notify_client:
            client.send_json({"type": "left"})

    def stats(self):
        with self.lock:
            return {"rooms": len(self.rooms), "queue": len(self.queue), "clients": len(self.clients),
                    "matches": self.matches, "results": self.results, "bounces": self.bounces,
                    "watchdog_kicks": self.watchdog_kicks}


TRAIN3D_HUB = Train3DHub()


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "FinvizTool/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if VERBOSE:
            sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
            sys.stdout.flush()

    # ---- helpers
    def _send(self, status, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, status=200):
        self._send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _error(self, status, message):
        self._json({"ok": False, "error": message}, status)

    # ---- routes
    def do_HEAD(self):
        self.do_GET(head=True)

    def do_POST(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if path == "/portfolio/api/backtest":
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                if n > 200000:
                    self._error(413, "요청이 너무 큽니다.")
                    return
                raw = self.rfile.read(n) if n > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    self._error(400, "JSON 본문이 올바르지 않습니다.")
                    return
                if not isinstance(payload, dict):
                    self._error(400, "JSON 객체가 필요합니다.")
                    return
                import portfolio_core
                res = portfolio_core.run_backtest(payload)
                self._json(res, 200 if res.get("ok") else 400)
                return
            self._error(404, "지원하지 않는 POST 경로입니다: %s" % path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            self._error(500, "서버 내부 오류가 발생했습니다. 콘솔 로그를 확인하세요.")

    def do_GET(self, head=False):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            qs = urllib.parse.parse_qs(parsed.query)

            # ---- 기차게임 3D 머리잡기 온라인 PvP: WebSocket 업그레이드 (/train3d/ws) ----
            if path == TRAIN3D_WS_PATH:
                self._train3d_ws()
                return

            if path == "/api/health":
                self._json({"ok": True, "app": "finviz-tool", "tickers": TICKERS.count(),
                            "builtin": sorted(load_builtin().keys()), "version": "1.0",
                            "train3d_ws": TRAIN3D_HUB.stats()})
                return
            if path == "/api/tickers":
                q = (qs.get("q") or [""])[0]
                try:
                    limit = int((qs.get("limit") or ["12"])[0])
                except ValueError:
                    limit = 12
                items = [{"t": r["t"], "name": r["name"], "cik": r["cik"]}
                         for r in TICKERS.search(q, max(1, min(limit, 40)))]
                if q.strip():
                    extra = builtin_search(q, limit)
                    seen = {x["t"] for x in extra}
                    items = extra + [x for x in items if x["t"] not in seen]
                self._json({"ok": True, "items": items[:limit], "total": TICKERS.count()})
                return
            if path == "/api/screener":
                sp = os.path.join(BASE_DIR, "screener.json")
                if not os.path.isfile(sp):
                    self._error(404, "screener.json 이 없습니다.")
                    return
                with open(sp, "rb") as f:
                    body = f.read()
                self._send(200, body, "application/json; charset=utf-8",
                           {"Cache-Control": "public, max-age=300"})
                return
            if path == "/api/rates":
                force = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                mk = ((qs.get("market") or qs.get("country") or ["us"])[0] or "us").lower()
                if mk in ("eu", "fr", "eur", "eurozone", "france"):
                    data = build_rates_fr(force=force)
                    cache_age = None
                    try:
                        cache_age = time.time() - os.path.getmtime(os.path.join(CACHE_DIR, "rates-fr.json"))
                    except OSError:
                        pass
                    # 스냅샷으로 응답했으면(12시간 지난 캐시·기본값) 배경에서 최신값을 받아 둔다.
                    if cache_age is None or cache_age > RATES_FR_TTL:
                        _rates_fr_background()
                    self._json({"ok": True, "data": data})
                    return
                self._json({"ok": True, "data": build_rates(force=force)})
                return
            if path.startswith("/api/company/"):
                raw = path[len("/api/company/"):]
                ticker = _safe_ticker(resolve_alias(raw)[0] or raw)
                if not ticker:
                    self._error(400, "티커가 필요합니다.")
                    return
                force = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                data = build_company(ticker, force=force)
                self._json({"ok": True, "data": data})
                return
            # ---- 채권앱 (/bond) · 포트폴리오 (/portfolio): 같은 서버에 붙인 공개 서브앱 ----
            if path in ("/bond", "/bond/"):
                self._static("/bond/index.html", head)
                return
            if path == "/bond/api/load":
                import bond_core
                self._json(bond_core.build_snapshot(force=False))
                return
            if path == "/bond/api/refresh":
                import bond_core
                self._json(bond_core.build_snapshot(force=True))
                return
            # ---- 기차게임 3D (/train3d): Three.js 자체 호스팅 + no-store 로 항상 최신 HTML ----
            if path in ("/train3d", "/train3d/"):
                self._static("/train3d/index.html", head, cache="no-store, max-age=0")
                return
            if path == "/train3d/three.module.js":
                self._static("/train3d/three.module.js", head, cache="no-cache, max-age=0")
                return
            if path in ("/portfolio", "/portfolio/"):
                self._static("/portfolio/index.html", head)
                return
            if path == "/portfolio/api/load":
                import portfolio_core
                self._json(portfolio_core.load_default())
                return
            self._static(path, head)
        except ToolError as e:
            log("API 오류", self.path, e.message)
            self._error(e.status, e.message)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            self._error(500, "서버 내부 오류가 발생했습니다. 콘솔 로그를 확인하세요.")

    def _train3d_ws(self):
        """RFC 6455 WebSocket 업그레이드 — 기차게임 3D 머리잡기 온라인 PvP."""
        if self.command == "HEAD":
            self._error(405, "WebSocket 업그레이드가 필요합니다.")
            return
        upgrade = (self.headers.get("Upgrade") or "").lower()
        key = (self.headers.get("Sec-WebSocket-Key") or "").strip()
        if "websocket" not in upgrade or not key:
            self._json({"ok": False, "error": "WebSocket upgrade required", "ws": TRAIN3D_WS_PATH}, 426)
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        try:
            self.wfile.write((
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Accept: " + accept + "\r\n\r\n"
            ).encode("ascii"))
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        self.close_connection = True
        sock = self.connection
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        hub = TRAIN3D_HUB
        client = hub.new_client(self)
        reader = WSReader(sock)
        last_data = time.time()
        last_ping = 0.0
        frag = b""
        frag_op = 0
        close_code = 1000
        try:
            while client.alive:
                try:
                    frame = reader.try_parse()
                except WSProtocolError as pe:
                    close_code = pe.code
                    break
                if frame is None:
                    if reader.eof:
                        break
                    try:
                        reader.pump(0.5)
                    except (OSError, ConnectionResetError, BrokenPipeError):
                        break
                    now = time.time()
                    if now - last_data > WS_IDLE_CLOSE_SEC:
                        close_code = 1001
                        break
                    if now - last_data > WS_IDLE_PING_SEC and now - last_ping > 8.0:
                        last_ping = now
                        client.send_raw(_ws_frame(0x9, b"pk"))
                    continue
                fin, opcode, payload = frame
                last_data = time.time()
                client.last_msg_at = last_data
                if opcode == 0x8:      # close
                    break
                if opcode == 0x9:      # ping -> pong
                    client.send_raw(_ws_frame(0xA, payload))
                    continue
                if opcode == 0xA:      # pong
                    continue
                if opcode not in (0x0, 0x1, 0x2):
                    continue
                if opcode == 0x0:
                    frag += payload
                    if not fin:
                        if len(frag) > WS_MAX_PAYLOAD:
                            close_code = 1009
                            break
                        continue
                    payload = frag
                    opcode = frag_op
                    frag = b""
                    frag_op = 0
                elif not fin:
                    frag = payload
                    frag_op = opcode
                    continue
                if opcode != 0x1:
                    continue           # 바이너리 프레임은 무시
                try:
                    text = payload.decode("utf-8")
                except UnicodeDecodeError:
                    client.send_json({"type": "error", "code": "bad_utf8", "message": "UTF-8 이 아닙니다."})
                    continue
                try:
                    msg = json.loads(text)
                except Exception:
                    client.send_json({"type": "error", "code": "bad_json", "message": "JSON 을 해석할 수 없습니다."})
                    continue
                try:
                    hub.handle(client, msg)
                except Exception:
                    traceback.print_exc()
                    client.send_json({"type": "error", "code": "server_error", "message": "메시지 처리 중 오류."})
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                client.send_close(close_code)
            except Exception:
                pass
            client.alive = False
            hub.disconnect(client)

    def _static(self, path, head=False, cache=None):
        if path in ("", "/"):
            path = "/index.html"
        rel = path.lstrip("/")
        full = os.path.normpath(os.path.join(BASE_DIR, rel))
        if not full.startswith(BASE_DIR + os.sep) and full != BASE_DIR:
            self._error(403, "접근할 수 없는 경로입니다.")
            return
        if not os.path.isfile(full):
            self._error(404, "파일이 없습니다: %s" % rel)
            return
        ext = os.path.splitext(full)[1].lower()
        ctype = CONTENT_TYPES.get(ext, "application/octet-stream")
        with open(full, "rb") as f:
            body = f.read()
        if cache is not None:
            extra = {"Cache-Control": cache}
        elif ext == ".html":
            extra = {"Cache-Control": "no-cache"}
        elif ext == ".json":
            extra = {"Cache-Control": "public, max-age=300"}
        else:
            extra = {}
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if not head:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass


def serve(port=DEFAULT_PORT, open_browser=True, host=HOST, scan=True):
    """serve(port, open_browser, host, scan)

    로컬: host=127.0.0.1, scan=True (포트가 사용 중이면 다음 포트로).
    클라우드: PORT 환경변수가 지정된 경우 host=0.0.0.0, scan=False (지정된 포트 하나만).
    """
    ensure_dirs()
    httpd = None
    chosen = None
    tries = PORT_TRIES if scan else 1
    for i in range(tries):
        p = port + i
        try:
            httpd = ThreadingHTTPServer((host, p), Handler)
            httpd.daemon_threads = True
            chosen = p
            break
        except OSError as e:
            log("포트 %d 사용 중 (%s) → 다음 포트 시도" % (p, e))
    if httpd is None:
        print("사용 가능한 포트를 찾지 못했습니다 (%d~%d)." % (port, port + tries - 1))
        sys.exit(1)

    shown = HOST if host in ("0.0.0.0", "::") else host
    url = "http://%s:%d/" % (shown, chosen)
    print("")
    print("  주식앱 — 미국 전 상장사 실시간 조회")
    print("  주소: %s" % url)
    print("  종료: Ctrl+C")
    print("")

    # 상장사 목록은 백그라운드로 미리 받아 둔다.
    def warm():
        try:
            TICKERS.ensure()
            log("상장사 목록 준비 완료: %d개" % len(TICKERS.rows))
        except Exception as e:
            log("상장사 목록 준비 실패(요청 시 재시도):", e)
    threading.Thread(target=warm, daemon=True).start()

    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
    finally:
        httpd.server_close()


def main():
    ap = argparse.ArgumentParser(description="주식앱 서버 (로컬·클라우드 공용)")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--host", default=None)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--refresh-tickers", action="store_true")
    args = ap.parse_args()
    global VERBOSE
    VERBOSE = not args.quiet

    # 클라우드(Render 등)는 PORT 환경변수로 포트를 넘긴다.
    env_port = (os.environ.get("PORT") or "").strip()
    if env_port.isdigit():
        port = int(env_port)
        host = args.host or PUBLIC_HOST
        scan = False
        open_browser = False
    else:
        port = args.port or DEFAULT_PORT
        host = args.host or HOST
        scan = True
        open_browser = not args.no_browser

    ensure_dirs()
    if args.refresh_tickers:
        try:
            TICKERS.ensure(force=True)
            print("상장사 목록 갱신: %d개" % len(TICKERS.rows))
        except Exception as e:
            print("갱신 실패:", e)
    serve(port=port, open_browser=open_browser, host=host, scan=scan)


if __name__ == "__main__":
    main()
