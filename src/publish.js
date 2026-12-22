/**
 * 抖音自动发布
 *   0) 拉取随机视频（自动做人脸 / 文字检测：均匀10帧含文字即换）后二次剪辑去重
 *   1) 上传创作者后台，等待转码
 *   3) 填标题
 *   4) 打开封面面板 -> AI封面 -> AI生成封面 -> 选生成结果 -> 完成
 *   5) 发布
 * 用法:
 *   xvfb-run -a node src/publish.js --title "标题" [--video 路径] [--dry-run] [--no-edit]
 */
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const { fetchVideo } = require('./fetchVideo');
const { processVideo } = require('./processVideo');
const { getCopy } = require('./getCopy');

const PROFILE = path.resolve(__dirname, '../profile');
const DEBUG = path.resolve(__dirname, '../debug');
const UPLOAD_URL = 'https://creator.douyin.com/creator-micro/content/upload';

// 本次运行产生的视频文件，结束时统一清理，避免 videos/ 越积越多
const WORK_FILES = new Set();
function cleanupVideos() {
  for (const f of WORK_FILES) {
    try {
      if (f && fs.existsSync(f)) {
        fs.unlinkSync(f);
        console.log('[清理] 已删除', path.basename(f));
      }
    } catch {}
  }
  WORK_FILES.clear();
}

const args = process.argv.slice(2);
const has = (n) => args.includes(n);
const val = (n, d) => { const i = args.indexOf(n); return i >= 0 && args[i + 1] ? args[i + 1] : d; };

const DRY = has('--dry-run');
const NO_COVER = has('--no-cover');

// 话题池（接口文案后自动追加 2 个）
const TOPICS = [
  '今日份快乐', '生活碎片', '治愈系', '日常记录', '氛围感',
  '对镜变装', '宝藏分享', '解压时刻', '谁懂啊', '记录生活',
  '这也太好看了吧', '快乐源泉', '日常vlog', '有点意思', '随手拍',
];
let TITLE = val('--title', '');
const TOPIC_COUNT = Number(val('--topics', '2'));
// 话题来源: platform=平台按画面推荐(默认) | pool=固定话题池
const TOPIC_SOURCE = val('--topic-source', process.env.TOPIC_SOURCE || 'platform');

let step = 0;
async function shot(page, label) {
  fs.mkdirSync(DEBUG, { recursive: true });
  step += 1;
  const f = path.join(DEBUG, `${String(step).padStart(2, '0')}-${label}.png`);
  try { await page.screenshot({ path: f }); console.log(`   [shot] ${path.basename(f)}`); } catch {}
}
async function tryClick(page, selector, opts = {}) {
  try {
    const el = page.locator(selector).first();
    if (await el.count() && (await el.isVisible().catch(() => false))) {
      await el.click({ timeout: opts.timeout || 5000 });
      return true;
    }
  } catch {}
  return false;
}
async function dismissTooltips(page) {
  for (const t of ['我知道了', '我知道啦', '好的', '立即体验', '跳过']) await tryClick(page, `button:has-text("${t}")`);
}

const shuffle = (arr) => [...arr].sort(() => Math.random() - 0.5);

/** 自动加话题：优先点平台推荐话题（真实标签），不足则手打 #话题 */
async function addTopics(page, n) {
  if (n <= 0) return [];
  // 话题写在「作品简介」编辑框里（标题 input 限 30 字）
  const intro = page.locator('div[contenteditable=true]:visible, textarea:visible').first();
  if (await intro.count().catch(() => 0)) {
    await intro.click({ timeout: 5000 }).catch(() => {});
    await page.keyboard.press('End');
  }
  await page.waitForTimeout(400);

  const chips = await page
    .evaluate(() => {
      const out = [];
      document.querySelectorAll('body *').forEach((el) => {
        if (el.childElementCount) return;
        const t = (el.textContent || '').trim();
        if (/^#[^\s#]{2,14}$/.test(t)) {
          const r = el.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) out.push(t);
        }
      });
      return [...new Set(out)];
    })
    .catch(() => []);

  const added = [];
  if (TOPIC_SOURCE === 'platform') {
    for (const c of shuffle(chips).slice(0, n)) {
      try {
        await page.getByText(c, { exact: true }).first().click({ timeout: 2500 });
        added.push(c);
        await page.waitForTimeout(500);
      } catch {}
    }
  }
  if (added.length < n) {
    const fill = shuffle(TOPICS)
      .filter((t) => !added.includes('#' + t))
      .slice(0, n - added.length)
      .map((t) => '#' + t)
      .join(' ');
    await page.keyboard.type(' ' + fill, { delay: 30 });
    added.push(...fill.split(' '));
  }
  return added;
}

async function main() {
  let videoPath = val('--video', '');
  let autoFetched = false;
  if (!videoPath) {
    videoPath = await fetchVideo();
    autoFetched = true;
    WORK_FILES.add(videoPath);
  }

  // 0) 二次剪辑去重（--no-edit 可跳过）
  if (!has('--no-edit')) {
    console.log('[0] 剪辑处理:', path.basename(videoPath));
    const edited = await processVideo(videoPath, { deleteSource: autoFetched });
    if (edited !== videoPath) WORK_FILES.add(edited);
    videoPath = edited;
  }

  const browser = await chromium.launchPersistentContext(PROFILE, {
    headless: false,
    executablePath: '/usr/bin/google-chrome',
    viewport: { width: 1440, height: 960 },
    locale: 'zh-CN',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--lang=zh-CN', '--remote-debugging-port=9222'],
  });
  const page = browser.pages()[0] || (await browser.newPage());
  page.setDefaultTimeout(60000);

  try {
    await page.goto(UPLOAD_URL, { waitUntil: 'domcontentloaded', timeout: 60000 });
    await page.waitForTimeout(4000);
    if ((await page.locator('text=扫码登录').count()) > 0) throw new Error('登录态失效，需重新扫码: bash start.sh');
    await dismissTooltips(page);
    await shot(page, 'page');

    // 1) 上传
    console.log('[1] 上传视频:', path.basename(videoPath));
    const fileInput = page.locator('input[type=file]').first();
    await fileInput.waitFor({ state: 'attached', timeout: 30000 });
    await fileInput.setInputFiles(videoPath);

    // 2) 等转码完成（标题框出现）
    console.log('[2] 等待上传/转码...');
    const titleInput = page.locator('input[placeholder*="填写作品标题"]').first();
    await titleInput.waitFor({ state: 'visible', timeout: 300000 });
    await page.waitForTimeout(5000);
    await dismissTooltips(page);
    await shot(page, 'uploaded');

    // 3) 标题（来自一言接口）
    if (!TITLE) {
      TITLE = await getCopy();
    }
    if (TITLE) {
      console.log('[3] 文案:', TITLE);
      await titleInput.click();
      await page.keyboard.press('Control+A');
      await page.keyboard.press('Delete');
      await titleInput.type(TITLE, { delay: 25 });
      await page.waitForTimeout(800);

      // 3.1 话题
      if (TOPIC_COUNT > 0) {
        const added = await addTopics(page, TOPIC_COUNT);
        console.log(`   话题: ${added.join(' ') || '(无)'}`);
        await page.waitForTimeout(1000);
        // 关掉 # 触发的联想下拉，避免遮挡后续点击
        await page.keyboard.press('Escape').catch(() => {});
        await page.locator('text=基础信息').first().click({ timeout: 3000 }).catch(() => {});
        await page.waitForTimeout(600);
      }
      const desc = await page
        .evaluate(() => {
          const boxes = [...document.querySelectorAll('[contenteditable=true], textarea')];
          return boxes.map((b) => (b.innerText || b.value || '').trim()).filter(Boolean).join(' | ');
        })
        .catch(() => '');
      console.log(`   作品描述: ${TITLE} ⏎ ${desc.replace(/\n/g, ' ').slice(0, 120)}`);
      await shot(page, 'desc-filled');
    }

    // 4) AI 封面
    if (has('--hold')) {
      const secs = Number(val('--hold', '600'));
      console.log(`[hold] 暂停 ${secs}s，CDP 调试口 127.0.0.1:9222`);
      await shot(page, 'hold');
      await page.waitForTimeout(secs * 1000);
    }
    if (!NO_COVER) {
      console.log('[4] 平台 AI 智能推荐封面');
      const countPlaceholders = () =>
        page.evaluate(() =>
          [...document.querySelectorAll('div,span')].filter(
            (e) => e.childElementCount === 0 && (e.textContent || '').trim() === '选择封面'
          ).length
        ).catch(() => -1);
      const before = await countPlaceholders();

      // 4.1 等待平台自动生成 AI 推荐封面
      let ready = false;
      for (let i = 0; i < 50; i++) {
        ready = await page
          .evaluate(() => {
            const generating = document.body.innerText.includes('AI智能推荐封面生成中');
            return !generating && document.querySelectorAll('[class^=recommendCover-]').length > 0;
          })
          .catch(() => false);
        if (ready) break;
        await page.waitForTimeout(3000);
      }
      await shot(page, 'ai-ready');
      if (!ready) {
        console.log('   ⚠ AI 推荐封面未就绪，跳过封面步骤');
      } else {
        // 4.2 点击第一张 AI 推荐封面 -> 弹确认框
        console.log('   点击 AI 推荐封面...');
        await page.locator('[class^=recommendCover-]').first().click({ timeout: 15000 });
        await page.waitForTimeout(2500);
        await shot(page, 'cover-confirm');

        // 4.3 确认应用
        let ok = await tryClick(page, 'button:has-text("确定")');
        if (!ok) ok = await tryClick(page, '[role=dialog] button:has-text("确定")');
        if (!ok) ok = await tryClick(page, 'text=确定');
        await page.waitForTimeout(5000);
        await shot(page, 'cover-applied');

        const after = await countPlaceholders();
        console.log(
          before >= 0 && after >= 0 && after < before
            ? `   ✅ AI 封面已应用（占位 ${before} -> ${after}）`
            : `   ⚠ 封面状态未确认（占位 ${before} -> ${after}）`
        );
      }
      // 4.4 关掉可能出现的「设置竖封面」引导
      if (await tryClick(page, 'text=暂不设置')) console.log('   跳过竖封面引导');
      await page.waitForTimeout(2000);
      await shot(page, 'after-cover');
    }

    // 5) 发布
    if (DRY) {
      console.log('[dry-run] 停在发布前，截图见 debug/');
      return;
    }
    console.log('[5] 发布');
    const pub = page.locator('button:visible').filter({ hasText: /^发布$/ }).first();
    if (!(await pub.count())) throw new Error('找不到发布按钮');
    await pub.click();
    await page.waitForTimeout(6000);
    await shot(page, 'after-publish-click');

    // 5.1 设备风险验证（首次发布常触发）
    const smsDialog = await page
      .locator('input[placeholder*="验证码"]:visible, div:has-text("接收短信验证码")')
      .count()
      .catch(() => 0);
    if (smsDialog > 0) {
      console.log('[6] 触发短信验证，请求发送验证码...');
      const getBtn = page.getByText('获取验证码', { exact: true }).last();
      if (await getBtn.count().catch(() => 0)) await getBtn.click({ timeout: 5000 }).catch(() => {});
      else await tryClick(page, 'text=获取验证码');
      await page.waitForTimeout(2000);
      await shot(page, 'sms-requested');
      const codeFile = path.resolve(__dirname, '../sms.code');
      const deadline = Date.now() + 10 * 60 * 1000;
      let code = '';
      console.log('   等待验证码写入 sms.code (10 分钟内) ...');
      while (Date.now() < deadline) {
        if (fs.existsSync(codeFile)) {
          code = fs.readFileSync(codeFile, 'utf8').trim();
          if (code) break;
        }
        await page.waitForTimeout(3000);
      }
      if (!code) throw new Error('等待短信验证码超时');
      fs.unlinkSync(codeFile);
      console.log('   填入验证码并提交');
      const inp = page.locator('input[placeholder*="验证码"]:visible').first();
      await inp.click();
      await inp.type(code, { delay: 80 });
      await page.waitForTimeout(500);
      // 「验证」按钮是 div.uc-ui-verify_sms-verify_button，不是 button
      const verifyBtn = page.getByText('验证', { exact: true }).last();
      if (await verifyBtn.count().catch(() => 0)) await verifyBtn.click({ timeout: 8000 }).catch((e) => console.log('   验证按钮:', e.message));
      else await tryClick(page, '[class*=verify_button]');
      // 等验证遮罩消失
      try {
        await page.waitForFunction(
          () => {
            const m = document.getElementById('uc-second-verify');
            if (!m) return true;
            const r = m.getBoundingClientRect();
            return r.width === 0 || r.height === 0 || getComputedStyle(m).display === 'none';
          },
          { timeout: 40000 }
        );
        console.log('   ✅ 短信验证通过');
      } catch {
        console.log('   ⚠ 验证遮罩仍在，重试一次点击验证');
        await page.getByText('验证', { exact: true }).last().click({ timeout: 8000 }).catch(() => {});
        await page.waitForTimeout(8000);
      }
      await page.waitForTimeout(3000);
      await shot(page, 'sms-done');

      // 验证通过后再点一次发布
      const pub2 = page.locator('button:visible').filter({ hasText: /^发布$/ }).first();
      if (await pub2.count()) {
        await pub2.click({ timeout: 30000 }).catch((e) => console.log('   二次发布点击:', e.message));
        await page.waitForTimeout(10000);
      }
    }

    await page.waitForTimeout(8000);
    await shot(page, 'published');
    const body = (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ');
    const leftEditor = !page.url().includes('/content/post/video');
    if (/发布成功|作品发布成功/.test(body) || leftEditor) {
      console.log(`✅ 发布成功 (当前页面: ${page.url()})`);
    } else if (/发布失败|审核不通过|违规|风控/.test(body)) {
      throw new Error('发布被拒: ' + body.slice(0, 300));
    } else {
      console.log('[?] 结果未知，看 debug/ 最后一张截图。页面片段:', body.slice(0, 300));
    }
  } catch (e) {
    console.error('❌', e.message);
    await shot(page, 'error');
    process.exitCode = 1;
  } finally {
    // browser.close 偶尔会一直挂住；最多等 10 秒后强制结束，避免残留进程占着运行锁
    await Promise.race([
      browser.close().catch(() => {}),
      new Promise((r) => setTimeout(r, 10000)),
    ]);
    cleanupVideos();
    process.exit(process.exitCode || 0);
  }
}

// 兜底看门狗：任意步骤卡死时也保证进程能自行退出（run.sh 另有 15 分钟 timeout）
const watchdog = setTimeout(() => {
  console.error('❌ 运行超时，强制退出');
  process.exit(124);
}, Number(process.env.RUN_TIMEOUT_MS || 14 * 60 * 1000));
watchdog.unref();

main().catch((e) => {
  console.error('❌', e && e.message ? e.message : e);
  cleanupVideos();
  process.exit(1);
});
