/** 打开内容管理页，截图并打印作品列表，用于确认发布结果 */
const { chromium } = require('playwright');
const path = require('path');

const PROFILE = path.resolve(__dirname, '../profile');
const URL = 'https://creator.douyin.com/creator-micro/content/manage?enter_from=publish';

(async () => {
  const browser = await chromium.launchPersistentContext(PROFILE, {
    headless: false,
    executablePath: '/usr/bin/google-chrome',
    viewport: { width: 1440, height: 960 },
    locale: 'zh-CN',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--lang=zh-CN'],
  });
  const page = browser.pages()[0] || (await browser.newPage());
  await page.goto(URL, { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.waitForTimeout(8000);
  const p = path.resolve(__dirname, '../debug/manage.png');
  require('fs').mkdirSync(path.dirname(p), { recursive: true });
  await page.screenshot({ path: p });
  console.log('shot:', p);
  const text = (await page.locator('body').innerText().catch(() => '')).replace(/\n{2,}/g, '\n');
  console.log(text.slice(0, 1500));
  await browser.close().catch(() => {});
})();
