"""서버를 띄우고 PER·PSR·주가 추이 + 금리 표를 데스크톱/모바일에서 캡처·검증한다."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

APP = "/workspace/apps/finviz-tool"

s = socket.socket()
s.bind(("127.0.0.1", 0))
PORT = s.getsockname()[1]
s.close()

proc = subprocess.Popen([sys.executable, os.path.join(APP, "server.py"), "--port", str(PORT), "--no-browser"],
                        cwd=APP, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
URL = "http://127.0.0.1:%d/" % PORT
for i in range(60):
    try:
        urllib.request.urlopen(URL + "api/health", timeout=1).read()
        break
    except Exception:
        time.sleep(0.3)
print("server", URL, "pid", proc.pid)

res = {}
with sync_playwright() as p:
    br = p.chromium.launch()
    for tag, W, H in (("desktop", 1280, 800), ("mobile", 390, 844)):
        pg = br.new_page(viewport={"width": W, "height": H}, device_scale_factor=2)
        errs = []
        pg.on("console", lambda m: errs.append("[%s] %s" % (m.type, m.text)) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errs.append("[pageerror] %s" % e))
        pg.goto(URL, wait_until="load")
        pg.wait_for_timeout(1500)
        pg.evaluate("t => setTicker(t)", "GOOGL")
        pg.wait_for_timeout(300)
        pg.click('#tabs button[data-tab="val"]')
        pg.wait_for_timeout(600)
        info = pg.evaluate("""() => {
          const de = document.documentElement;
          const tb = document.getElementById('ratetable');
          const svg = document.getElementById('valchart');
          const rows = [...tb.querySelectorAll('tbody tr')];
          return {
            kpi: [...document.querySelectorAll('#rkpi .k b')].map(e=>e.textContent),
            kpiLabels: [...document.querySelectorAll('#rkpi .k em')].map(e=>e.textContent),
            ref: document.getElementById('rref').textContent.slice(0,150),
            tableRows: rows.length,
            tableHead: [...tb.querySelectorAll('thead th')].map(e=>e.textContent.replace(/\\s+/g,' ').trim()),
            firstRow: [...rows[0].children].map(e=>e.textContent),
            lastRow: [...rows[rows.length-1].children].map(e=>e.textContent),
            tableDisplay: getComputedStyle(tb).display,
            tableW: Math.round(tb.getBoundingClientRect().width),
            wrapW: Math.round(tb.parentElement.clientWidth),
            scrollable: tb.parentElement.scrollWidth > tb.parentElement.clientWidth,
            chartH: Math.round(svg.getBoundingClientRect().height),
            horiz: de.scrollWidth > window.innerWidth + 1,
            overlayDefault: [...document.querySelectorAll('#rtog button')].map(b=>b.className),
            legendDefault: document.getElementById('vlegend').textContent.slice(0,120)
          };
        }""")
        pg.locator("#p-val").screenshot(path=os.path.join(APP, "preview-rates-%s.png" % tag))
        # 토글 3개 켜고 다시 캡처
        pg.evaluate("""() => { ['ff','y1','y10'].forEach(k=>document.querySelector('#rtog button[data-r="'+k+'"]').click()); }""")
        pg.wait_for_timeout(400)
        info["overlayOn"] = pg.evaluate("""() => {
          const svg = document.getElementById('valchart');
          const strokes = [...svg.querySelectorAll('path')].map(p=>p.getAttribute('stroke'));
          return {btnOn: [...document.querySelectorAll('#rtog button')].map(b=>b.className),
                  ratePaths: strokes.filter(s=>['#0f766e','#c2410c','#be123c'].includes(s)).length,
                  legend: document.getElementById('vlegend').textContent.slice(0,160)};
        }""")
        pg.locator("#p-val").screenshot(path=os.path.join(APP, "preview-rates-overlay-%s.png" % tag))
        # 1년·일봉 모드에서도 금리 겹치기 동작 확인
        pg.click('#valmode button[data-m="1y"]')
        pg.wait_for_timeout(500)
        info["overlay1y"] = pg.evaluate("""() => {
          const svg = document.getElementById('valchart');
          const strokes = [...svg.querySelectorAll('path')].map(p=>p.getAttribute('stroke'));
          return {ratePaths: strokes.filter(s=>['#0f766e','#c2410c','#be123c'].includes(s)).length,
                  legend: document.getElementById('vlegend').textContent.slice(0,120)};
        }""")
        pg.locator("#p-val").screenshot(path=os.path.join(APP, "preview-rates-overlay-1y-%s.png" % tag))
        pg.click('#valmode button[data-m="5y"]')
        # 월별 표
        pg.click('#rmode button[data-m="1y"]')
        pg.wait_for_timeout(300)
        info["monthlyRows"] = pg.evaluate("() => document.querySelectorAll('#ratetable tbody tr').length")
        info["monthlyFirst"] = pg.evaluate("() => [...document.querySelectorAll('#ratetable tbody tr')[0].children].map(e=>e.textContent)")
        pg.locator("#ratesec").screenshot(path=os.path.join(APP, "build/rates-%s-monthly.png" % tag))
        # 다른 종목에서도 금리 표가 유지되는지
        pg.evaluate("t => setTicker(t)", "META")
        pg.wait_for_timeout(400)
        info["metaRows"] = pg.evaluate("() => document.querySelectorAll('#ratetable tbody tr').length")
        # 기존 탭 회귀 확인
        reg = {}
        for tab in ("sankey", "table", "bars"):
            pg.click('#tabs button[data-tab="%s"]' % tab)
            pg.wait_for_timeout(350)
            reg[tab] = pg.evaluate("""() => ({
              sankeyPaths: document.querySelectorAll('#sankey path').length,
              tableRows: document.querySelectorAll('#ftable tbody tr').length,
              barCards: document.querySelectorAll('#bars .barcard').length,
              on: document.querySelector('.panel.on') ? document.querySelector('.panel.on').id : null
            })""")
        pg.click('#tabs button[data-tab="screener"]')
        pg.wait_for_timeout(600)
        reg["screener"] = pg.evaluate("""() => ({
          rows: document.querySelectorAll('#scrtable tbody tr').length,
          stat: (document.getElementById('scrStat')||{}).textContent,
          on: document.querySelector('.panel.on') ? document.querySelector('.panel.on').id : null
        })""")
        info["regression"] = reg
        info["console"] = errs
        res[tag] = info
        pg.close()
    br.close()

proc.terminate()
try:
    log = proc.communicate(timeout=8)[0].decode("utf-8", "replace")
except Exception:
    proc.kill()
    log = ""
print("---- server log ----")
print("\n".join([l for l in log.splitlines() if "/api/" in l or "오류" in l][-14:]))
print(json.dumps(res, ensure_ascii=False, indent=1))
