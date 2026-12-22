const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: '/usr/bin/google-chrome',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--lang=zh-CN'],
  });
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    userAgent:
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    locale: 'zh-CN',
  });
  const page = await ctx.newPage();
  const url = process.argv[2] || 'https://creator.douyin.com/creator-micro/content/upload';
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 }).catch((e) => console.log('goto:', e.message));
  await page.waitForTimeout(5000);
  console.log('URL:', page.url());
  console.log('TITLE:', await page.title());
  await page.screenshot({ path: '/root/douyin-bot/smoke.png', fullPage: false });
  console.log('saved smoke.png');
  await browser.close();
})();
