/**
 * 抖音扫码登录 + 元素级远程控制
 *  GET /                     实时截图页面（图片可点，兼容手动点击）
 *  GET /shot.png             当前截图
 *  GET /status               状态文本
 *  GET /click-text?text=xx   跨 frame 用文本定位并点击
 *  GET /fill?text=xx&value=  跨 frame 定位输入框并填值
 *  GET /press?key=Enter      按键
 *  GET /code?value=123456    自动定位验证码输入框填入并提交
 */
const { chromium } = require('playwright');
const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = Number(process.argv[2] || 8890);
const PROFILE = path.resolve(__dirname, '../profile');
const SHOT = path.resolve(__dirname, '../login-shot.png');
const LOGIN_URL = 'https://creator.douyin.com/creator-micro/content/upload';

let shotBuf = Buffer.alloc(0);
let status = '启动中...';
let page = null;
let ctx = null;
let autoSmsClicked = false;

/** 在所有 frame 里查找匹配元素 */
async function inFrames(selectorFn) {
  for (const f of page.frames()) {
    try {
      const el = await f.evaluateHandle(selectorFn);
      if (el && !(await el.evaluate((n) => n === null || n === undefined))) return el;
    } catch {}
  }
  return null;
}

/** 用可见文本定位并点击（跨 frame） */
async function clickText(text) {
  const rx = new RegExp(text);
  for (const f of page.frames()) {
    const el = f.locator(`text=${text}`).first();
    try {
      if (await el.count()) { await el.click({ timeout: 6000 }); return `clicked(${text})`; }
    } catch (e) {}
    try {
      const any = await f.locator('*:visible').filter({ hasText: rx }).last();
      if (await any.count()) { await any.click({ timeout: 4000 }); return `clicked-any(${text})`; }
    } catch (e) {}
  }
  throw new Error('未找到可点击文本: ' + text);
}

async function fillText(label, value) {
  for (const f of page.frames()) {
    for (const sel of [
      `input[placeholder*="${label}"]`,
      `textarea[placeholder*="${label}"]`,
      'input[type=tel]',
      'input[type=text]',
      'input[inputmode=numeric]',
    ]) {
      const el = f.locator(sel).first();
      try {
        if (await el.count() && (await el.isVisible())) {
          await el.click({ timeout: 4000 });
          await el.fill('', { timeout: 3000 }).catch(() => {});
          await el.type(value, { delay: 80 });
          return `filled(${sel})`;
        }
      } catch {}
    }
  }
  throw new Error('未找到输入框: ' + label);
}

const html = () => `<!doctype html><meta charset="utf-8"><title>抖音登录远程控制</title>
<body style="margin:0;background:#111;color:#eee;font-family:sans-serif;text-align:center">
<h3 style="margin:8px">抖音登录/验证 —— 点击图片即点击浏览器（2 秒刷新）</h3>
<p style="color:#8cf" id="st">${status}</p>
<img id="s" src="/shot.png" style="max-width:96vw;cursor:crosshair" />
<script>
let w=0,h=0;const img=document.getElementById('s');
img.onload=()=>{w=img.naturalWidth;h=img.naturalHeight;};
img.onclick=e=>{const r=img.getBoundingClientRect();
 const x=Math.round((e.clientX-r.left)*w/r.width),y=Math.round((e.clientY-r.top)*h/r.height);
 fetch('/click?x='+x+'&y='+y).then(r=>r.text()).then(t=>document.getElementById('st').textContent='点击 '+x+','+y+' -> '+t);};
setInterval(()=>{img.src='/shot.png?'+Date.now();
 fetch('/status').then(r=>r.text()).then(t=>document.getElementById('st').textContent=t);},2000);
</script></body>`;

const server = http.createServer(async (req, res) => {
  const u = new URL(req.url, 'http://x');
  const p = u.pathname;
  const send = (code, body, type = 'text/plain; charset=utf-8') => {
    res.writeHead(code, { 'Content-Type': type, 'Cache-Control': 'no-store' });
    res.end(body);
  };
  try {
    if (p === '/shot.png') {
      if (!shotBuf.length) return send(404, 'no');
      res.writeHead(200, { 'Content-Type': 'image/png', 'Cache-Control': 'no-store' });
      return res.end(shotBuf);
    }
    if (p === '/status') return send(200, status);
    if (p === '/click') {
      const x = Number(u.searchParams.get('x')), y = Number(u.searchParams.get('y'));
      if (page) { await page.mouse.click(x, y); await page.waitForTimeout(600); }
      status = `已点击 ${x},${y}`;
      return send(200, 'ok');
    }
    if (p === '/click-text') {
      const r = await clickText(u.searchParams.get('text') || '');
      status = r;
      return send(200, r);
    }
    if (p === '/fill') {
      const r = await fillText(u.searchParams.get('text') || '', u.searchParams.get('value') || '');
      status = r;
      return send(200, r);
    }
    if (p === '/code') {
      const v = u.searchParams.get('value') || '';
      const r = await fillText('验证码', v);
      await page.waitForTimeout(500);
      for (const t of ['确认', '提交', '确定', '验证', '登录']) {
        try { if (await clickText(t)) break; } catch {}
      }
      status = `已提交验证码`;
      return send(200, r);
    }
    if (p === '/type') {
      if (page) await page.keyboard.type(u.searchParams.get('text') || '', { delay: 60 });
      return send(200, 'ok');
    }
    if (p === '/press') {
      if (page) await page.keyboard.press(u.searchParams.get('key') || 'Enter');
      return send(200, 'ok');
    }
    if (p === '/frames') {
      const info = page.frames().map((f) => f.url().slice(0, 120));
      return send(200, JSON.stringify(info, null, 2), 'application/json');
    }
    return send(200, html(), 'text/html; charset=utf-8');
  } catch (e) {
    return send(500, String(e.message || e));
  }
});
server.listen(PORT, '0.0.0.0');

(async () => {
  const browser = await chromium.launchPersistentContext(PROFILE, {
    headless: false,
    executablePath: '/usr/bin/google-chrome',
    viewport: { width: 1360, height: 900 },
    locale: 'zh-CN',
    args: [
      '--no-sandbox', '--disable-dev-shm-usage', '--lang=zh-CN', '--window-size=1360,900',
      '--remote-debugging-port=9222',
    ],
  });
  ctx = browser;
  page = browser.pages()[0] || (await browser.newPage());
  await page.goto(LOGIN_URL, { waitUntil: 'domcontentloaded', timeout: 60000 });
  status = '请扫码';
  console.log(`[+] 控制台: http://127.0.0.1:${PORT}/`);

  const t0 = Date.now();
  const TIMEOUT = 45 * 60 * 1000;

  setInterval(async () => {
    try {
      shotBuf = await page.screenshot({ type: 'png' });
      fs.writeFileSync(SHOT, shotBuf);
    } catch {}
  }, 2000);
  try { shotBuf = await page.screenshot({ type: 'png' }); fs.writeFileSync(SHOT, shotBuf); } catch {}

  // 自动流程：登录成功 / 自动触发短信验证
  setInterval(async () => {
    try {
      const cookies = await browser.cookies('https://creator.douyin.com');
      if (cookies.some((c) => c.name === 'sessionid' || c.name === 'sessionid_ss')) {
        status = '登录成功';
        clearInterval(this);
      }
      if (!autoSmsClicked) {
        let has = false;
        for (const f of page.frames()) {
          try { if (await f.locator('text=身份验证').count()) has = true; } catch {}
        }
        if (has) {
          const r = await clickText('接收短信验证码');
          autoSmsClicked = true;
          status = `${r} —— 等待短信验证码，把码发我`;
          console.log('[*] 已点击 接收短信验证码');
        }
      }
      if (Date.now() - t0 > TIMEOUT) status = '超时，请重启服务';
    } catch {}
  }, 3000);
})();
