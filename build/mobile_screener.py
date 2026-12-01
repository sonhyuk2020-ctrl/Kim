"""모바일(390x844) 스크리너 표 실측 검증.

  python3 build/mobile_screener.py [--shot path.png] [--scroll]

로컬 server.py 를 띄우고 헤드리스 크롬(모바일 뷰포트)으로 스크리너 탭을 열어
표가 실제로 그려지는지, 행을 눌러 분석 화면으로 넘어가는지, 헤더/탭이 잘리지
않는지(가로 넘침·겹침)를 수치로 확인한다.
"""
import json, os, subprocess, sys, time, urllib.request
from playwright.sync_api import sync_playwright

APP = '/workspace/apps/finviz-tool'
PORT = int(os.environ.get('PORT', '8765'))
BASE = 'http://127.0.0.1:%d' % PORT
SHOT = '/workspace/.shots/finviz_mobile.png'
SCROLL = False
argv = sys.argv[1:]
if '--shot' in argv:
    SHOT = argv[argv.index('--shot') + 1]
if '--scroll' in argv:
    SCROLL = True


def wait_health(timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(BASE + '/api/health', timeout=3) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(0.4)
    raise RuntimeError('server not up')


PROBE = r"""() => {
  const q = s => document.querySelector(s);
  const tbl = q('#scrtable');
  const wrap = q('.scrtablewrap');
  const rows = tbl ? tbl.querySelectorAll('tbody tr[data-t]') : [];
  const cs = tbl ? getComputedStyle(tbl) : null;
  const tw = wrap ? getComputedStyle(wrap) : null;
  const r0 = rows[0] ? rows[0].getBoundingClientRect() : null;
  const rect = e => { if (!e) return null; const b = e.getBoundingClientRect();
    return {x: +b.x.toFixed(1), y: +b.y.toFixed(1), w: +b.width.toFixed(1), h: +b.height.toFixed(1), bottom: +b.bottom.toFixed(1)}; };
  const top = q('header.top'), tabs = q('#tabs'), phead = q('#p-screener .phead');
  // 가로로 넘치는 요소
  const over = [...document.querySelectorAll('body *')].filter(e => {
    const b = e.getBoundingClientRect();
    return b.width > 0 && b.right > window.innerWidth + 1 && getComputedStyle(e).position !== 'fixed';
  }).slice(0, 8).map(e => (e.tagName + '.' + (e.className || '')).slice(0, 60));
  // 화면에 그려진 행 수(세로로 잘리지 않은 완전한 행)
  const wrapB = wrap ? wrap.getBoundingClientRect() : null;
  let visibleRows = 0, paintedRows = 0;
  rows.forEach(tr => { const b = tr.getBoundingClientRect();
    if (b.height > 0) paintedRows++;
    if (wrapB && b.top >= wrapB.top - 0.5 && b.bottom <= wrapB.bottom + 0.5) visibleRows++; });
  const firstCells = rows[0] ? [...rows[0].children].map(td => td.innerText.trim()) : [];
  const cols = tbl ? [...tbl.querySelectorAll('thead th')].filter(th => getComputedStyle(th).display !== 'none').map(th => th.innerText.replace(/\s+/g,' ').trim()) : [];
  return {
    viewport: [innerWidth, innerHeight],
    docScrollW: document.documentElement.scrollWidth,
    bodyScrollW: document.body.scrollWidth,
    scrollY: Math.round(scrollY),
    scrState: (typeof SCR !== 'undefined' ? SCR.state : null),
    scrRows: (typeof SCR !== 'undefined' && SCR.view ? SCR.view.length : null),
    tableDisplay: cs && cs.display, tableRows: rows.length, paintedRows, visibleRows,
    tableRect: rect(tbl), wrapRect: rect(wrap), wrapOverflowX: tw && tw.overflowX,
    firstRowText: firstCells.slice(0, 6).join(' | '),
    visibleCols: cols,
    header: rect(top || document.querySelector('.top')), tabs: rect(tabs), phead: rect(phead),
    tabsVisible: tabs ? (tabs.getBoundingClientRect().height > 20) : false,
    tabsFit: tabs ? [tabs.scrollWidth, tabs.clientWidth] : null,
    tabLabels: tabs ? [...tabs.querySelectorAll('button')].map(b => b.innerText.trim()) : [],
    headerOverlapsTabs: (top && tabs) ? (top.getBoundingClientRect().bottom > tabs.getBoundingClientRect().top + 0.5 && getComputedStyle(top).position === 'sticky') : null,
    overflow: over,
    pagerText: (q('#scrPage') || {}).innerText ? q('#scrPage').innerText.replace(/\s+/g,' ').slice(0,80) : '',
    err: (q('#notice') && q('#notice').classList.contains('on')) ? q('#notice').innerText.slice(0,200) : ''
  };
}"""

srv = subprocess.Popen([sys.executable, 'server.py', '--port', str(PORT), '--no-browser', '--quiet'],
                       cwd=APP, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                       env=dict(os.environ, SSL_CERT_FILE=os.environ.get('SSL_CERT_FILE', '/etc/ssl/certs/ca-certificates.crt')))
fail = 0
try:
    wait_health()
    with sync_playwright() as p:
        br = p.chromium.launch(args=['--no-sandbox'])
        pg = br.new_page(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                         is_mobile=True, has_touch=True,
                         user_agent='Mozilla/5.0 (Linux; Android 14; SM-S918N) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36')
        errs, cons = [], []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.on('console', lambda m: cons.append('[%s] %s' % (m.type, m.text)) if m.type == 'error' else None)
        pg.goto(BASE + '/', wait_until='load')
        # 스크리너 로딩 완료까지
        try:
            pg.wait_for_function("() => typeof SCR !== 'undefined' && SCR.state === 'ok'", timeout=45000)
        except Exception as e:
            print('!! screener load timeout:', e)
            fail += 1
        pg.wait_for_timeout(600)
        st = pg.evaluate(PROBE)
        print('--- first view ---')
        for k, v in st.items():
            print('%-14s %s' % (k, v))
        if st['tableDisplay'] != 'table':
            print('!! table display =', st['tableDisplay']); fail += 1
        if st['paintedRows'] < 10:
            print('!! painted rows =', st['paintedRows']); fail += 1
        if st['visibleRows'] < 3:
            print('!! visible rows in wrap =', st['visibleRows']); fail += 1
        if st['docScrollW'] > st['viewport'][0] + 1:
            print('!! horizontal page overflow', st['docScrollW'], '>', st['viewport'][0]); fail += 1
        if st['tabsFit'] and st['tabsFit'][0] > st['tabsFit'][1] + 1:
            print('!! tab bar clipped', st['tabsFit'], st['tabLabels']); fail += 1
        if st['headerOverlapsTabs']:
            print('!! sticky header covers tab bar'); fail += 1
        if st['overflow']:
            print('!! overflowing elements', st['overflow']); fail += 1
        pg.screenshot(path=SHOT)
        print('shot:', SHOT)

        # 위로 조금 스크롤해서 sticky 헤더 아래 탭이 잘리지 않는지
        pg.evaluate("() => window.scrollTo(0, 240)")
        pg.wait_for_timeout(400)
        st2 = pg.evaluate(PROBE)
        print('--- scrolled 240 ---')
        print('header', st2['header'], 'tabs', st2['tabs'], 'phead', st2['phead'])
        pg.screenshot(path=SHOT.replace('.png', '-scrolled.png'))
        pg.evaluate("() => window.scrollTo(0, 0)")
        pg.wait_for_timeout(300)

        # 터치로 첫 행 누르기 → 분석 화면 전환 (내장 종목 우선: 네트워크 없이도 전환 검증)
        t = pg.evaluate("""() => {
          const rows = [...document.querySelectorAll('#scrtable tbody tr[data-t]')];
          const built = rows.find(r => DATA.c[r.dataset.t] && DATA.c[r.dataset.t].fy);
          return built ? built.dataset.t : (rows[0] ? rows[0].dataset.t : null);
        }""")
        print('tap target row:', t, '(builtin' if t in ('GOOGL', 'META', 'MSFT', 'MO', 'LHX') else '(network)', ')')
        if t:
            row = pg.query_selector('#scrtable tbody tr[data-t="%s"]' % t)
            box = row.bounding_box()
            if box:
                pg.touchscreen.tap(box['x'] + 40, box['y'] + box['height'] / 2)
            pg.wait_for_timeout(1200)
            try:
                pg.wait_for_function("t => typeof S !== 'undefined' && S.t === t", arg=t, timeout=60000)
            except Exception:
                print('!! row tap did not load', t)
            after = pg.evaluate("() => ({tab: (typeof S!=='undefined'?S.tab:null), t: (typeof S!=='undefined'?S.t:null), panel: (document.querySelector('.panel.on')||{}).id, hash: location.hash, notice: (document.querySelector('#notice.on')||{}).innerText})")
            print('after tap:', after)
            if after['tab'] != 'sankey' or after['panel'] != 'p-sankey':
                print('!! tap did not open analysis'); fail += 1
            print('screener tap -> OK' if after['t'] == t else '!! loaded different ticker')
            if after['t'] != t:
                fail += 1
            def sankey_kids():
                return pg.evaluate("() => { const s = document.querySelector('#sankey'); return s ? s.children.length : 0; }")
            svg = sankey_kids()
            if svg < 3:
                pg.wait_for_timeout(900)
                svg = sankey_kids()
            print('sankey groups after tap:', svg)
            if svg < 3:
                print('!! analysis screen empty'); fail += 1
            pg.screenshot(path=SHOT.replace('.png', '-analysis.png'))
        print('page errors:', errs)
        print('console errors:', cons)
        fail += len(errs) + len(cons)
        br.close()
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()

print('RESULT:', 'PASS' if fail == 0 else 'FAIL(%d)' % fail)
sys.exit(1 if fail else 0)
