/**
 * 通过 CDP 连接正在运行的登录浏览器，做诊断/操作（无需重启，不掉登录态）
 *   node src/debug.js probe        打印 frame、关键元素坐标与可点性
 *   node src/debug.js js-click "接收短信验证码"   用 JS 直接派发 click
 *   node src/debug.js shot [name]  截图
 */
const { chromium } = require('playwright');
const path = require('path');

const [mode, ...rest] = process.argv.slice(2);

(async () => {
  const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const ctx = browser.contexts()[0];
  const pages = ctx.pages();
  console.log('pages:', pages.map((p) => p.url()));
  const page = pages.find((p) => p.url().includes('creator.douyin.com')) || pages[0];
  console.log('use:', page.url());
  for (const f of page.frames()) console.log('frame:', f.url().slice(0, 100));

  if (mode === 'probe') {
    const out = await page.evaluate(() => {
      const info = [];
      const walk = (root) => {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = walker.nextNode())) {
          if (/接收短信验证码|发送短信验证|身份验证/.test(n.textContent || '')) {
            const el = n.parentElement;
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            info.push({
              text: n.textContent.trim().slice(0, 30),
              tag: el.tagName + '.' + (el.className || '').toString().slice(0, 50),
              rect: [r.left, r.top, r.width, r.height].map(Math.round),
              display: cs.display, visibility: cs.visibility, pe: cs.pointerEvents,
              zIndex: cs.zIndex,
              topEl: top ? top.tagName + '.' + (top.className || '').toString().slice(0, 60) : null,
            });
          }
        }
      };
      walk(document);
      document.querySelectorAll('iframe').forEach((f) => {
        try { if (f.contentDocument) walk(f.contentDocument); } catch (e) { info.push({ iframe: f.src.slice(0, 80), crossOrigin: true }); }
      });
      return { info, scroll: [window.scrollX, window.scrollY], dpr: devicePixelRatio, vp: [innerWidth, innerHeight] };
    });
    console.log(JSON.stringify(out, null, 2));
  }

  if (mode === 'js-click') {
    const text = rest[0] || '接收短信验证码';
    let done = false;
    for (const f of page.frames()) {
      try {
        const el = f.locator(`text=${text}`).first();
        if (await el.count()) {
          const r = await el.boundingBox();
          console.log('bbox', r);
          await el.evaluate((n) => {
            const b = n;
            for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
              b.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
            }
          });
          done = true;
          break;
        }
      } catch (e) { console.log('frame err', e.message); }
    }
    console.log(done ? 'dispatched' : 'not found');
    await page.waitForTimeout(2500);
  }

  if (mode === 'click') {
    const [x, y] = rest.map(Number);
    await page.mouse.move(x, y, { steps: 5 });
    await page.mouse.click(x, y);
    console.log('clicked', x, y);
    await page.waitForTimeout(2000);
  }

  if (mode === 'dump') {
    const t = await page.frames().map((f) => f.url());
    const body = await page.locator('body').innerText().catch(() => '');
    console.log(t, '\n---\n', body.replace(/\n{2,}/g, '\n').slice(0, 3000));
  }

  if (mode === 'eval') {
    const expr = rest.join(' ');
    const r = await page.evaluate(`(() => { ${expr} })()`);
    console.log(JSON.stringify(r, null, 2));
  }

  if (mode === 'act') {
    // node src/debug.js act "选择封面"  —— 文本定位点击（主 frame）
    const text = rest.join(' ');
    const el = page.locator(`text=${text}`).first();
    const cnt = await el.count();
    console.log('count', cnt);
    if (cnt) { console.log('bbox', await el.boundingBox()); await el.click({ timeout: 5000 }); console.log('clicked'); }
    await page.waitForTimeout(3000);
  }

  if (mode === 'shot') {
    const p = path.resolve(__dirname, '../debug', `${rest[0] || 'shot'}.png`);
    require('fs').mkdirSync(path.dirname(p), { recursive: true });
    await page.screenshot({ path: p });
    console.log(p);
  }
  await browser.close().catch(() => {});
})();
