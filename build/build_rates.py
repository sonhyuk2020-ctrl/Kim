#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""미국 금리 시계열 빌더 — FRED 공개 CSV(DGS1/DGS2/DGS10/DFEDTARU/DFEDTARL)에서
실제 값을 받아 index.html 내장용 JSON(rates_data.json)을 만든다.

  python3 build_rates.py            # rates_data.json 갱신
  python3 build_rates.py --embed    # index.html 의 RATES 스크립트도 교체
"""
import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(BASE)
OUT = os.path.join(BASE, "rates_data.json")
SERIES = ["DGS1", "DGS2", "DGS10", "DFEDTARU", "DFEDTARL"]
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s"


def fetch(tag):
    # FRED(graph) 는 브라우저형 User-Agent 를 붙이면 응답이 멈추는 경우가 있어 헤더 없이 요청한다.
    req = urllib.request.Request(FRED % tag)
    with urllib.request.urlopen(req, timeout=45) as r:
        raw = r.read().decode("utf-8", "replace")
    out = {}
    for line in raw.splitlines()[1:]:
        p = line.strip().split(",")
        if len(p) < 2:
            continue
        d, v = p[0], p[1].strip()
        if not v or v == "." or v == "":
            continue
        try:
            out[d] = float(v)
        except ValueError:
            continue
    return out


def last_on_or_before(series, d, floor=None):
    """d 이하 가장 최근 관측일/값"""
    cur = d
    for _ in range(10):
        if cur in series:
            return cur, series[cur]
        cur = (datetime.strptime(cur, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        if floor and cur < floor:
            break
    return None, None


def r2(v):
    return None if v is None else round(v + 0.0, 2)


def main():
    s = {t: fetch(t) for t in SERIES}
    days_sorted = sorted(s["DGS10"].keys())
    last_day = days_sorted[-1]
    ff_days = sorted(s["DFEDTARU"].keys())
    ff_day = ff_days[-1]

    def row(d):
        _, ff_hi = last_on_or_before(s["DFEDTARU"], d)
        _, ff_lo = last_on_or_before(s["DFEDTARL"], d)
        _, y1 = last_on_or_before(s["DGS1"], d)
        _, y2 = last_on_or_before(s["DGS2"], d)
        _, y10 = last_on_or_before(s["DGS10"], d)
        return {"date": d, "ffLo": r2(ff_lo), "ffHi": r2(ff_hi),
                "y1": r2(y1), "y2": r2(y2), "y10": r2(y10)}

    start = "2021-01-01"
    # 연도별: 각 연도 마지막 관측일 (2026은 최신)
    annual = []
    for yr in range(2021, 2027):
        cand = [d for d in days_sorted if d[:4] == str(yr)]
        if not cand:
            continue
        d = cand[-1]
        r = row(d)
        r["label"] = str(yr)
        r["ytd"] = (yr == int(last_day[:4]))
        annual.append(r)

    # 월별: 최근 13개월 (월 마지막 관측일)
    monthly = []
    d0 = date(int(last_day[:4]), int(last_day[5:7]), 1)
    months = []
    for k in range(14):
        y = d0.year
        m = d0.month - k
        while m <= 0:
            m += 12
            y -= 1
        months.append("%04d-%02d" % (y, m))
    months = list(reversed(months))[-13:]
    for mo in months:
        cand = [d for d in days_sorted if d[:7] == mo]
        if not cand:
            continue
        d = cand[-1]
        r = row(d)
        r["label"] = mo
        r["mtd"] = (mo == last_day[:7])
        monthly.append(r)

    # 주별(5년): ISO 주 마지막 관측일
    weekly = []
    by_week = {}
    for d in days_sorted:
        if d < "2021-11-01":
            continue
        w = datetime.strptime(d, "%Y-%m-%d").strftime("%G-%V")
        by_week[w] = d  # 정렬되어 있으므로 마지막 값이 남는다
    for w in sorted(by_week):
        d = by_week[w]
        r = row(d)
        weekly.append([d, r["ffHi"], r["y1"], r["y10"], r["y2"]])

    # 일별(1년)
    daily = []
    one_year_ago = (datetime.strptime(last_day, "%Y-%m-%d") - timedelta(days=370)).strftime("%Y-%m-%d")
    for d in days_sorted:
        if d < one_year_ago:
            continue
        r = row(d)
        daily.append([d, r["ffHi"], r["y1"], r["y10"], r["y2"]])

    k = row(last_day)
    kf = row(ff_day)
    data = {
        "src": "FRED · 미 재무부(국채) / 연준(기준금리)",
        "asOf": last_day,
        "asOfFF": ff_day,
        "kpi": {"date": last_day, "ffLo": kf["ffLo"], "ffHi": kf["ffHi"],
                "y1": k["y1"], "y2": k["y2"], "y10": k["y10"]},
        "annual": annual,
        "monthly": monthly,
        "weekly": weekly,
        "daily": daily,
        "built": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print("wrote", OUT, os.path.getsize(OUT), "bytes")
    print("asOf", data["asOf"], "kpi", data["kpi"])
    print("annual", [(a["label"], a["ffLo"], a["ffHi"], a["y1"], a["y10"]) for a in annual])
    print("monthly rows", len(monthly), "weekly", len(weekly), "daily", len(daily))

    if "--embed" in sys.argv:
        embed(data)


def embed(data):
    html_path = os.path.join(APP, "index.html")
    with open(html_path, encoding="utf-8") as f:
        html = f.read()
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    marker = '<script id="fvrates" type="application/json">'
    if marker in html:
        pre, rest = html.split(marker, 1)
        _, post = rest.split("</script>", 1)
        html = pre + marker + js + "</script>" + post
    else:
        anchor = '<script>\n"use strict";'
        html = html.replace(anchor, marker + js + "</script>\n" + anchor, 1)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    print("embedded rates into", html_path, os.path.getsize(html_path), "bytes")


if __name__ == "__main__":
    main()
