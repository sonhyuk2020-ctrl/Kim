# -*- coding: utf-8 -*-
"""
포트폴리오 백엔드 (표준 라이브러리 전용)
projects/portfolio-app/app.py 의 백테스트 로직을 Flask 없이 server.py 에서 부를 수 있게 옮긴 모듈.
server.py 가  GET  /portfolio/api/load     ->  load_default()
             POST /portfolio/api/backtest ->  run_backtest(payload)
로 호출한다.
"""
import datetime
import json
import os
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed


UA = {"User-Agent": "Mozilla/5.0"}
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
DEFAULT_CACHE = os.path.join(DATA_DIR, "pf_default_cache.json")

DEFAULT_REQ = {
    "holdings": [
        {"sym": "WMT", "date": "1998-02-03", "amt": 500},
        {"sym": "T", "date": "1998-02-03", "amt": 400},
    ],
    "endDate": "",
    "benchmark": "^GSPC",
}


def _parse_date(s, fallback=None):
    try:
        return datetime.date.fromisoformat((s or "").strip()[:10])
    except Exception:
        return fallback


def _choose_interval(start_d, end_d):
    days = (end_d - start_d).days
    if days <= 1100:
        return "1d"
    return "1wk"


def _fetch_series(sym, start_d, end_d, interval):
    # Add small buffer around start/end
    p1 = int(datetime.datetime.combine(start_d - datetime.timedelta(days=10), datetime.time.min, tzinfo=datetime.timezone.utc).timestamp())
    p2 = int(datetime.datetime.combine(end_d + datetime.timedelta(days=3), datetime.time.max, tzinfo=datetime.timezone.utc).timestamp())
    enc = urllib.parse.quote(sym.upper().strip(), safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{enc}?period1={p1}&period2={p2}&interval={interval}"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=7) as r:
        d = json.loads(r.read().decode("utf-8"))
    chart = d.get("chart", {})
    if not chart.get("result"):
        err = (chart.get("error") or {}).get("description") or "데이터 없음"
        raise ValueError(f"{sym}: {err}")
    res = chart["result"][0]
    meta = res.get("meta") or {}
    ts = res.get("timestamp") or []
    quote_close = (res.get("indicators", {}).get("quote", [{}])[0].get("close")) or []
    adj_list = (res.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose") or quote_close

    pts = []
    seen = set()
    for t, a, c in zip(ts, adj_list, quote_close):
        if a is None and c is None:
            continue
        dt = datetime.datetime.fromtimestamp(t, datetime.timezone(datetime.timedelta(hours=-5))).strftime("%Y-%m-%d")
        if dt in seen:
            continue
        seen.add(dt)
        av = round(float(a if a is not None else c), 4)
        cv = round(float(c if c is not None else a), 4)
        if av > 0 and cv > 0:
            pts.append([dt, av, cv])
    if not pts:
        raise ValueError(f"{sym}: 유효한 가격 데이터 없음")
    name = meta.get("shortName") or meta.get("longName") or sym.upper()
    ftd_ts = meta.get("firstTradeDate")
    first_trade = None
    if ftd_ts is not None:
        try:
            first_trade = datetime.datetime.fromtimestamp(int(ftd_ts), datetime.timezone(datetime.timedelta(hours=-5))).strftime("%Y-%m-%d")
        except Exception:
            first_trade = None
    if not first_trade:
        first_trade = pts[0][0]
    return {"sym": sym.upper().strip(), "name": name, "firstTradeDate": first_trade, "pts": pts}


def run_backtest(payload):
    raw_holdings = payload.get("holdings") or []
    holdings = []
    for h in raw_holdings[:10]:
        sym = str(h.get("sym") or "").upper().strip()
        dt = _parse_date(h.get("date"))
        try:
            amt = float(h.get("amt") or 0)
        except Exception:
            amt = 0
        if sym and dt and amt > 0:
            holdings.append({"sym": sym, "date": dt.isoformat(), "dObj": dt, "amt": amt})
    if not holdings:
        return {"ok": False, "error": "유효한 종목이 없습니다."}

    today = datetime.date.today()
    end_d = _parse_date(payload.get("endDate"), today)
    if end_d > today:
        end_d = today
    min_start = min(h["dObj"] for h in holdings)
    if end_d <= min_start:
        return {"ok": False, "error": "종료일은 가장 이른 매수일보다 뒤여야 합니다."}

    bench = str(payload.get("benchmark") or "").upper().strip()
    interval = _choose_interval(min_start, end_d)

    unique_syms = []
    for h in holdings:
        if h["sym"] not in unique_syms:
            unique_syms.append(h["sym"])
    if bench and bench not in ("NONE", "") and bench not in unique_syms:
        unique_syms.append(bench)

    series_map = {}
    errors = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(_fetch_series, s, min_start, end_d, interval): s for s in unique_syms}
        for f in as_completed(futs):
            s = futs[f]
            try:
                series_map[s] = f.result()
            except Exception as e:
                errors.append(str(e))

    # Strict validation: reject missing tickers and buy dates before actual listing date
    if errors:
        return {"ok": False, "error": "존재하지 않는 티커이거나 조회 실패: " + " / ".join(errors)}

    date_errors = []
    for h in holdings:
        s_obj = series_map.get(h["sym"])
        if not s_obj:
            date_errors.append(f"{h['sym']}: 존재하지 않는 티커입니다.")
            continue
        ftd = s_obj.get("firstTradeDate")
        if ftd and h["date"] < ftd:
            date_errors.append(f"{h['sym']} ({s_obj['name']}): 상장일({ftd}) 이전인 {h['date']}에는 매수할 수 없습니다.")
    if date_errors:
        return {"ok": False, "error": " · ".join(date_errors)}

    # Build compact aligned date grid from fetched series within [min_start, end_d]
    # Keep only dates <= end_d and >= min_start
    all_dates = sorted({
        p[0]
        for s in series_map.values()
        for p in s["pts"]
        if min_start.isoformat() <= p[0] <= end_d.isoformat()
    })
    # Cap points to ~700 max to keep payload well below 192KB
    if len(all_dates) > 700:
        step = len(all_dates) / 700.0
        picked = []
        i = 0.0
        while int(i) < len(all_dates):
            picked.append(all_dates[int(i)])
            i += step
        if picked[-1] != all_dates[-1]:
            picked.append(all_dates[-1])
        all_dates = picked

    compact_series = {}
    for sym, obj in series_map.items():
        # Forward fill onto all_dates using raw pts
        raw_pts = obj["pts"]
        idx = 0
        last_a = None
        last_c = None
        adj_arr = []
        cls_arr = []
        for dt in all_dates:
            while idx < len(raw_pts) and raw_pts[idx][0] <= dt:
                last_a = raw_pts[idx][1]
                last_c = raw_pts[idx][2]
                idx += 1
            adj_arr.append(last_a)
            cls_arr.append(last_c)
        # Also record exact first available point on/after each holding's date
        compact_series[sym] = {
            "name": obj["name"],
            "firstTradeDate": obj.get("firstTradeDate"),
            "adj": adj_arr,
            "cls": cls_arr,
        }

    return {
        "ok": True,
        "interval": interval,
        "startDate": all_dates[0] if all_dates else min_start.isoformat(),
        "endDate": all_dates[-1] if all_dates else end_d.isoformat(),
        "dates": all_dates,
        "holdings": [{"sym": h["sym"], "date": h["date"], "amt": h["amt"]} for h in holdings],
        "benchmark": bench if (bench and bench != "NONE" and bench in compact_series) else "",
        "series": compact_series,
        "errors": errors,
    }


def load_default():
    """기본 예시 포트폴리오(WMT·T 1998년 매수) 결과. 캐시가 있으면 그대로 돌려준다."""
    try:
        if os.path.exists(DEFAULT_CACHE):
            with open(DEFAULT_CACHE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("ok") and data.get("dates"):
                return data
    except Exception:
        pass
    data = run_backtest(DEFAULT_REQ)
    if data.get("ok"):
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp = DEFAULT_CACHE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, separators=(",", ":"))
            os.replace(tmp, DEFAULT_CACHE)
        except Exception:
            pass
    return data
