#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""나스닥 스크리너 CSV -> screener.json (경량 열 지향 포맷)

사용:
    python3 build/build_screener.py <csv> [출력경로]

포맷
{
  "asOf": "2026-12-15", "src": "...", "n": 7350,
  "sec": ["", "Basic Materials", ...],   # 섹터 사전(0 = 미분류)
  "ct":  ["", "United States", ...],     # 국가 사전(0 = 미분류)
  "ind": ["", "Aluminum", ...],          # 산업 사전(0 = 미분류)
  "rows": [["A","Agilent Technologies Inc.",180.145,0.956,50788,927035,1,5,12], ...],
      # [symbol, name, last sale($), %change, market cap($M), volume, country idx, sector idx, industry idx]
  "w": [12, 45, ...]                     # 워런트·유닛·권리증 행 인덱스
}
"""
import csv
import datetime
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(BASE, "screener.json")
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
    # 종목명 끝의 상투적 꼬리표는 화면에서 잘리므로 미리 정리
    n = re.sub(r"\s+Common Stock$", "", n)
    return n[:128]


def default_asof(path):
    """CSV 파일이 마지막으로 저장된 시각을 미국 동부 날짜로 쓴다(내려받은 날).
    실제 세션 날짜와 다를 수 있으니 모르면 세 번째 인자로 직접 넘긴다."""
    ts = os.path.getmtime(path)
    et = datetime.timezone(datetime.timedelta(hours=-5))
    return datetime.datetime.fromtimestamp(ts, et).date().isoformat()


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else None
    out = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_OUT
    asof = sys.argv[3] if len(sys.argv) > 3 else None
    if not src:
        print("usage: build_screener.py <csv> [out.json] [asOf YYYY-MM-DD]")
        return 2
    if not asof:
        asof = default_asof(src)
    with open(src, encoding="utf-8-sig", newline="") as f:
        raw = list(csv.DictReader(f))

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
    for r in raw:
        sym = (r.get("Symbol") or "").strip()
        if not sym:
            continue
        name = clean_name(r.get("Name"))
        p = num(r.get("Last Sale"))
        c = num(r.get("% Change"))
        mc = num(r.get("Market Cap"))
        vol = num(r.get("Volume"))
        m = int(round(mc / 1e6)) if mc else 0  # 백만 달러 단위
        row = [
            sym,
            name,
            round(p, 4) if p is not None else 0,
            round(c, 3) if c is not None else None,
            m,
            int(vol) if vol else 0,
            idx(r.get("Country"), ct_d, ct_i),
            idx(r.get("Sector"), sec_d, sec_i),
            idx(r.get("Industry"), ind_d, ind_i),
        ]
        if WARRANT_RE.search(name or "") or re.search(r"\.(WS|U|W|R|RT)$", sym, re.I):
            warrant.append(len(rows))
        rows.append(row)

    data = {
        "asOf": asof,
        "src": os.path.basename(src),
        "n": len(rows),
        "sec": sec_d,
        "ct": ct_d,
        "ind": ind_d,
        "rows": rows,
        "w": warrant,
    }
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with open(out, "w", encoding="utf-8") as f:
        f.write(body)
    print("rows=%d warrant=%d bytes=%d -> %s" % (len(rows), len(warrant), len(body.encode("utf-8")), out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
