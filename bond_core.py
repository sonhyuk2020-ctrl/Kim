# -*- coding: utf-8 -*-
"""
채권앱 백엔드 (표준 라이브러리 전용)
projects/bond-app/app.py 의 데이터 수집·캐시 로직을 Flask 없이 server.py 에서 부를 수 있게 옮긴 모듈.
server.py 가  GET /bond/api/load  ->  build_snapshot(force=False)
            GET /bond/api/refresh ->  build_snapshot(force=True)
로 호출한다.
"""
import csv
import datetime
import io
import json
import os
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed


DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
CACHE_PATH = os.path.join(DATA_DIR, "bond_cache.json")
CACHE_TTL_SEC = 15 * 60  # 15 min

TENORS = ["1M", "1.5M", "2M", "3M", "4M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y"]
REAL_TENORS = ["5Y", "7Y", "10Y", "20Y", "30Y"]

UA = {"User-Agent": "Mozilla/5.0"}


def _get(url, timeout=6):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8-sig")


def _fnum(s):
    s = (s or "").strip()
    if not s or s.lower() == "null":
        return None
    try:
        return round(float(s), 3)
    except ValueError:
        return None


def _parse_us_date(s):
    m, d, y = s.split("/")
    return f"{y}-{m.zfill(2)}-{d.zfill(2)}"


def _fetch_csv_rows(url):
    txt = _get(url, timeout=7)
    return list(csv.reader(io.StringIO(txt)))


def fetch_yields():
    year = datetime.datetime.utcnow().year
    years = [year - 1, year]
    nom_map = {}
    real_map = {}
    for y in years:
        try:
            rows = _fetch_csv_rows(
                f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                f"daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv"
            )
            for row in rows[1:]:
                if len(row) >= 15 and row[0]:
                    nom_map[_parse_us_date(row[0])] = [_fnum(row[i + 1]) for i in range(14)]
        except Exception:
            pass
        try:
            rows = _fetch_csv_rows(
                f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                f"daily-treasury-rates.csv/{y}/all?type=daily_treasury_real_yield_curve&field_tdr_date_value={y}&page&_format=csv"
            )
            for row in rows[1:]:
                if len(row) >= 6 and row[0]:
                    real_map[_parse_us_date(row[0])] = [_fnum(row[i + 1]) for i in range(5)]
        except Exception:
            pass

    if not nom_map:
        return None
    dates = sorted(nom_map.keys())
    # Keep last 300 trading days to stay comfortably under 192KB response cap
    keep = dates[-300:]
    return {
        "asOf": keep[-1],
        "tenors": TENORS,
        "realTenors": REAL_TENORS,
        "nominal": [[d] + nom_map[d] for d in keep],
        "real": [[d] + real_map[d] for d in keep if d in real_map],
    }


def _simplify_auction(x):
    return {
        "cusip": x.get("cusip") or "",
        "type": x.get("securityType") or "",
        "term": x.get("securityTerm") or "",
        "reopen": x.get("reopening") == "Yes",
        "annDate": (x.get("announcementDate") or "")[:10],
        "aucDate": (x.get("competitiveAuctionCloseDate") or x.get("recordDate") or "")[:10],
        "issDate": (x.get("issueDate") or "")[:10],
        "matDate": (x.get("maturityDate") or "")[:10],
        "amtB": round(float(x["offeringAmount"]) / 1e9, 1) if x.get("offeringAmount") not in (None, "", "null") else None,
        "btc": _fnum(x.get("bidToCoverRatio")),
        "yield": _fnum(x.get("highYield")) or _fnum(x.get("highInvestmentRate")) or _fnum(x.get("highDiscountRate")),
    }


def fetch_auctions():
    up_raw = json.loads(_get("https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json", timeout=6))
    au_raw = json.loads(_get("https://www.treasurydirect.gov/TA_WS/securities/auctioned?format=json&days=21", timeout=6))

    upcoming = sorted(
        [_simplify_auction(x) for x in up_raw if x.get("cusip")],
        key=lambda r: (r["issDate"] or "9999", r["aucDate"] or "9999", r["term"]),
    )[:30]
    auctioned = sorted(
        [_simplify_auction(x) for x in au_raw if x.get("cusip")],
        key=lambda r: (r["aucDate"] or "", r["issDate"] or ""),
        reverse=True,
    )[:25]
    return {"upcoming": upcoming, "auctioned": auctioned}


def fetch_pd_volume():
    keys = [
        ("total", "PDGSWOEXTTOT"),
        ("tips", "PDTIPSTOT"),
        ("le2", "PDTRGSC-L2"),
        ("g2l3", "PDTRGSC-G2L3"),
        ("g3l6", "PDTRGSC-G3L6"),
        ("g6l7", "PDTRGSC-G6L7"),
        ("g7l11", "PDTRGSC-G7L11"),
        ("g11l21", "PDTRGSC-G11L21"),
        ("g21", "PDTRGSC-G21"),
    ]
    series = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {
            ex.submit(_get, f"https://markets.newyorkfed.org/api/pd/get/SBN2024/timeseries/{kid}.json", 6): name
            for name, kid in keys
        }
        for f in as_completed(futs):
            name = futs[f]
            try:
                d = json.loads(f.result())
                ts = d.get("pd", {}).get("timeseries", [])
                series[name] = {r["asofdate"]: int(float(r["value"])) for r in ts if r.get("value") not in (None, "", "null")}
            except Exception:
                series[name] = {}

    tot_map = series.get("total", {})
    if not tot_map:
        return None
    dates = sorted(tot_map.keys())[-52:]  # last 52 weeks
    latest = dates[-1]
    prev = dates[-2] if len(dates) > 1 else latest

    weekly = []
    for d in dates:
        tot = tot_map.get(d, 0)
        tips = series.get("tips", {}).get(d, 0)
        weekly.append([d, tot, tips])

    tenor_keys = [
        ("≤2Y", "le2"),
        ("2~3Y", "g2l3"),
        ("3~6Y", "g3l6"),
        ("6~7Y", "g6l7"),
        ("7~11Y", "g7l11"),
        ("11~21Y", "g11l21"),
        (">21Y", "g21"),
    ]
    breakdown = []
    coupon_sum = 0
    for label, k in tenor_keys:
        v = series.get(k, {}).get(latest, 0)
        pv = series.get(k, {}).get(prev, 0)
        coupon_sum += v
        breakdown.append({"label": label, "valB": round(v / 1000, 1), "prevB": round(pv / 1000, 1)})

    bills_est = max(0, tot_map.get(latest, 0) - coupon_sum)
    return {
        "asOf": latest,
        "totalB": round(tot_map.get(latest, 0) / 1000, 1),
        "prevTotalB": round(tot_map.get(prev, 0) / 1000, 1),
        "tipsB": round(series.get("tips", {}).get(latest, 0) / 1000, 1),
        "prevTipsB": round(series.get("tips", {}).get(prev, 0) / 1000, 1),
        "billsEstB": round(bills_est / 1000, 1),
        "weekly": weekly,  # [date, total_M, tips_M]
        "breakdown": breakdown,
    }


def fetch_market_vol():
    symbols = [
        ("ZN=F", "10Y 선물", "fut"),
        ("ZB=F", "30Y 선물", "fut"),
        ("TLT", "20년+ ETF", "etf"),
        ("IEF", "7~10년 ETF", "etf"),
        ("SHY", "1~3년 ETF", "etf"),
        ("SGOV", "초단기 ETF", "etf"),
    ]

    def one(sym, label, kind):
        try:
            d = json.loads(_get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1mo&interval=1d", 5))
            res = d["chart"]["result"][0]
            meta = res["meta"]
            ts = res.get("timestamp") or []
            vols = (res.get("indicators", {}).get("quote", [{}])[0].get("volume")) or []
            closes = (res.get("indicators", {}).get("quote", [{}])[0].get("close")) or []
            valid = [(t, v, c) for t, v, c in zip(ts, vols, closes) if v is not None and v > 0]
            if not valid:
                return None
            last_t, last_v, last_c = valid[-1]
            dt = datetime.datetime.fromtimestamp(last_t, datetime.timezone(datetime.timedelta(hours=-5))).strftime("%Y-%m-%d")
            avg20 = sum(x[1] for x in valid[:-1]) / max(1, len(valid) - 1) if len(valid) > 1 else last_v
            prev_c = valid[-2][2] if len(valid) > 1 and valid[-2][2] else meta.get("chartPreviousClose")
            px = round(last_c if last_c is not None else meta.get("regularMarketPrice", 0), 2)
            chg_pct = round(((px - prev_c) / prev_c) * 100, 2) if prev_c else None
            return {
                "sym": sym,
                "label": label,
                "kind": kind,
                "date": dt,
                "price": px,
                "chgPct": chg_pct,
                "vol": int(last_v),
                "avgVol": int(avg20),
                "ratio": round(last_v / avg20, 2) if avg20 else 1.0,
            }
        except Exception:
            return None

    out = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(one, s, l, k) for s, l, k in symbols]
        for f in futs:
            r = f.result()
            if r:
                out.append(r)
    return out


def fetch_news():
    items = []
    seen = set()
    feeds = [
        ("Treasury", "https://news.google.com/rss/search?q=Treasury+yields+when:7d&hl=en-US&gl=US&ceid=US:en"),
        ("Bond", "https://news.google.com/rss/search?q=US+bond+market+Fed+when:7d&hl=en-US&gl=US&ceid=US:en"),
        ("TLT", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=TLT,IEF&region=US&lang=en-US"),
    ]
    allow_kw = ("treasury", "bond", "yield", "fed", "rate", "inflation", "auction", "tlt", "debt", "spread", "credit", "coupon", "curve")
    for tag, url in feeds:
        try:
            xml_txt = _get(url, timeout=5)
            root = ET.fromstring(xml_txt)
            for it in root.findall(".//item"):
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                pub = (it.findtext("pubDate") or "").strip()
                src_el = it.find("source")
                src = src_el.text.strip() if (src_el is not None and src_el.text) else tag
                if not title or not link:
                    continue
                if tag == "TLT" and not any(k in title.lower() for k in allow_kw):
                    continue
                norm = title.lower()[:55]
                if norm in seen:
                    continue
                seen.add(norm)
                pub_short = " ".join(pub.split()[1:4]) if len(pub.split()) >= 4 else pub[:16]
                items.append({"title": title, "src": src, "date": pub_short, "link": link})
                if len(items) >= 12:
                    break
        except Exception:
            pass
        if len(items) >= 12:
            break
    return items


def load_cache():
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_cache(obj):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, separators=(",", ":"))
        os.replace(tmp, CACHE_PATH)
    except Exception:
        pass


def build_snapshot(force=False):
    cached = load_cache()
    now = time.time()
    if not force and cached and (now - cached.get("_ts", 0)) < CACHE_TTL_SEC:
        return {k: v for k, v in cached.items() if not k.startswith("_")}

    prev_data = {k: v for k, v in (cached or {}).items() if not k.startswith("_")}
    results = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        fmap = {
            ex.submit(fetch_yields): "yields",
            ex.submit(fetch_auctions): "auctions",
            ex.submit(fetch_pd_volume): "pdVolume",
            ex.submit(fetch_market_vol): "marketVol",
            ex.submit(fetch_news): "news",
        }
        for f in as_completed(fmap):
            name = fmap[f]
            try:
                val = f.result()
                results[name] = val if val else prev_data.get(name)
            except Exception:
                results[name] = prev_data.get(name)

    # Only save if we got meaningful data
    if results.get("yields") or results.get("auctions") or results.get("pdVolume"):
        to_save = dict(results)
        to_save["_ts"] = now
        save_cache(to_save)
    return results
