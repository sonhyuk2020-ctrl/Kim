#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""나스닥 스크리너 API(JSON) -> screener.json (기존 스키마 100% 동일)

build_screener.py 는 나스닥 사이트에서 내려받은 CSV를 입력으로 받는다.
이 스크립트는 같은 자료를 공식 스크리너 API에서 직접 받아 같은 스키마로 만든다.

사용:
    python3 build/fetch_screener.py --out screener.json --asof 2026-12-16
    python3 build/fetch_screener.py --json raw.json --out screener.json --asof 2026-12-16

포맷(build_screener.py 와 동일)
{
  "asOf": "2026-12-16", "src": "...", "n": 7350,
  "sec": ["", ...], "ct": ["", ...], "ind": ["", ...],   # 사전(0 = 미분류)
  "rows": [["A","Agilent Technologies Inc.",175.575,0.501,49500,1613557,1,2,3], ...],
      # [symbol, name, last sale($), %change, market cap($M), volume, country idx, sector idx, industry idx]
  "w": [12, 45, ...]                                     # 워런트·유닛·권리증 행 인덱스
}
"""
import argparse
import json
import os
import re
import sys
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = ("https://api.nasdaq.com/api/screener/stocks"
       "?tableonly=true&limit=25000&offset=0&download=true")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36")
# 2026-12-21: Akamai가 UA만으로는 응답을 보내지 않아(헤더만 보내고 타임아웃)
# Chrome 클라이언트 힌트(sec-ch-ua·sec-fetch-*)까지 보내야 200이 온다.
HEADERS = {
    "User-Agent": UA,
    "sec-ch-ua": '"Chromium";v="143", "Not A(Brand";v="24", "Google Chrome";v="143"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
    "sec-fetch-site": "same-site",
    "sec-fetch-mode": "cors",
    "sec-fetch-dest": "empty",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}
WARRANT_RE = re.compile(r"\bwarrants?\b|\bunits?\b|\brights?\b|\bwarrant[s]?[, ]|\bwarrant$", re.I)


def num(s):
    if s is None:
        return None
    s = str(s).strip().replace("$", "").replace(",", "").replace("%", "")
    if not s or s in ("--", "-", "N/A", "n/a"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def clean_name(n):
    n = re.sub(r"\s+", " ", (n or "").strip())
    n = re.sub(r"\s+Common Stock$", "", n)
    return n[:128]


def fetch(url=API):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=180) as r:
        body = r.read().decode("utf-8")
    j = json.loads(body)
    rows = j["data"]["rows"]
    return rows, body


def build(raw_rows, asof, src):
    sec_d, ct_d, ind_d = [""], [""], [""]
    sec_i, ct_i, ind_i = {}, {}, {}

    def idx(val, arr, map_):
        v = (val or "").strip()
        if not v:
            return 0
        if v not in map_:
            map_[v] = len(arr)
            arr.append(v)
        return map_[v]

    rows, warrant = [], []
    for r in raw_rows:
        sym = (r.get("symbol") or "").strip()
        if not sym:
            continue
        name = clean_name(r.get("name"))
        p = num(r.get("lastsale"))
        c = num(r.get("pctchange"))
        mc = num(r.get("marketCap"))
        vol = num(r.get("volume"))
        row = [
            sym,
            name,
            round(p, 4) if p is not None else 0,
            round(c, 3) if c is not None else None,
            int(round(mc / 1e6)) if mc else 0,
            int(vol) if vol else 0,
            idx(r.get("country"), ct_d, ct_i),
            idx(r.get("sector"), sec_d, sec_i),
            idx(r.get("industry"), ind_d, ind_i),
        ]
        if WARRANTY_HIT(name, sym):
            warrant.append(len(rows))
        rows.append(row)
    return {"asOf": asof, "src": src, "n": len(rows), "sec": sec_d, "ct": ct_d,
            "ind": ind_d, "rows": rows, "w": warrant}


def WARRANTY_HIT(name, sym):
    return bool(WARRANT_RE.search(name or "")) or bool(re.search(r"\.(WS|U|W|R|RT)$", sym, re.I))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="이미 받아 둔 API 응답 파일(없으면 API에서 새로 받는다)")
    ap.add_argument("--out", default=os.path.join(BASE, "screener.json"))
    ap.add_argument("--asof", required=True, help="실제 기준일(미국 장 마감일) YYYY-MM-DD")
    ap.add_argument("--src", default=None, help="src 표기(기본: API 주소)")
    ap.add_argument("--save-raw", default=None, help="받은 API 응답을 저장할 경로")
    a = ap.parse_args()

    if a.json:
        with open(a.json, encoding="utf-8") as f:
            raw_body = f.read()
        raw_rows = json.loads(raw_body)["data"]["rows"]
        src = a.src or os.path.basename(a.json)
    else:
        raw_rows, raw_body = fetch()
        src = a.src or "nasdaq_screener_api"
        if a.save_raw:
            with open(a.save_raw, "w", encoding="utf-8") as f:
                f.write(raw_body)

    data = build(raw_rows, a.asof, src)
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(body)
    print("rows=%d warrant=%d sec=%d ct=%d ind=%d bytes=%d asOf=%s -> %s"
          % (len(data["rows"]), len(data["w"]), len(data["sec"]), len(data["ct"]),
             len(data["ind"]), len(body.encode("utf-8")), data["asOf"], a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
