#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""screener.json 검증: 기준일·주가·등락률을 야후 일봉 종가와 대조한다.

사용:
    python3 build/verify_screener.py [screener.json] [--tickers NVDA,AAPL,...]
"""
import argparse
import datetime
import json
import os
import sys
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
DEFAULT = "NVDA,AAPL,MSFT,GOOGL,META,MO,LHX,AMZN,TSLA,AVGO,JPM,XOM,WMT,KO"


def yahoo_daily(t, rng="1mo"):
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d"
         % (urllib.parse.quote(t), rng))
    req = urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        j = json.load(r)
    res = j["chart"]["result"][0]
    ts = res["timestamp"]
    cl = res["indicators"]["quote"][0]["close"]
    out = []
    for x, c in zip(ts, cl):
        if c is None:
            continue
        d = datetime.datetime.fromtimestamp(x, datetime.timezone.utc).astimezone(
            datetime.timezone(datetime.timedelta(hours=-5))).date().isoformat()
        out.append((d, c))
    # 같은 날짜 중복은 마지막 값 유지
    seen = {}
    for d, c in out:
        seen[d] = c
    return sorted(seen.items())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default=os.path.join(BASE, "screener.json"))
    ap.add_argument("--tickers", default=DEFAULT)
    a = ap.parse_args()

    data = json.load(open(a.path, encoding="utf-8"))
    rows = data["rows"]
    by = {r[0]: r for r in rows}
    print("file:", a.path)
    print("asOf=%s n=%d src=%s sec=%d ct=%d ind=%d w=%d"
          % (data["asOf"], data["n"], data.get("src"), len(data["sec"]), len(data["ct"]),
             len(data["ind"]), len(data["w"])))
    assert data["n"] == len(rows), "n 과 rows 길이 불일치"
    assert all(len(r) == 9 for r in rows), "행 길이가 9가 아닌 행이 있음"
    syms = [r[0] for r in rows]
    assert len(set(syms)) == len(syms), "중복 티커 있음"
    print("top5 by cap:", [(r[0], r[4]) for r in sorted(rows, key=lambda r: -r[4])[:5]])
    print()

    tickers = [t.strip() for t in a.tickers.split(",") if t.strip()]
    print("%-7s %10s %8s | %-10s %10s | %s" % ("ticker", "screener", "chg%", "match date", "yahoo close", "diff%"))
    matched_dates = []
    for t in tickers:
        r = by.get(t)
        if not r:
            print("%-7s  (파일 없음)" % t)
            continue
        try:
            days = yahoo_daily(t)
        except Exception as e:
            print("%-7s  yahoo 오류: %s" % (t, e))
            continue
        p = r[2]

        def score(i):
            d, c = days[i]
            s = abs(c - p) / max(p, 1e-9) * 100
            if r[3] is not None and i > 0:
                prev = days[i - 1][1]
                s += abs((c - prev) / prev * 100 - r[3])
            return s

        cand = range(max(0, len(days) - 6), len(days))
        bi = min(cand, key=score)
        best = days[bi]
        diff = (p - best[1]) / best[1] * 100
        matched_dates.append(best[0])
        print("%-7s %10.3f %8.3f | %-10s %10.3f | %+0.3f%%" % (t, p, r[3] if r[3] is not None else float("nan"), best[0], best[1], diff))
        # 등락률 검증(전일 종가 대비)
        idx = bi
        if idx > 0:
            prev = days[idx - 1][1]
            calc = (best[1] - prev) / prev * 100
            if r[3] is not None and abs(calc - r[3]) > 0.15:
                print("      ! 등락률 불일치: 파일 %+0.3f%% vs 계산 %+0.3f%% (전일 %s %0.3f)"
                      % (r[3], calc, days[idx - 1][0], prev))
    print()
    if matched_dates:
        uniq = sorted(set(matched_dates))
        print("일치 세션:", uniq, "→ asOf 후보:", uniq[-1], "(파일 asOf:", data["asOf"] + ")")
    return 0


if __name__ == "__main__":
    import urllib.parse  # noqa: E402
    sys.exit(main())
