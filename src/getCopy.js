/**
 * 从一言接口取文案：https://api.qzqi.com/api/v1/Yiyan
 * 返回形如: document.write("温柔的晚风一定会吹散许多不愉快");
 * 取引号内文案，清洗后按长度截断。
 */
const API = process.env.COPY_API || 'https://api.qzqi.com/api/v1/Yiyan';
const MAX_LEN = Number(process.env.COPY_MAX_LEN || 30); // 作品标题行限 30 字

function extract(raw) {
  if (!raw) return '';
  let s = String(raw).trim();
  // document.write("...") / document.write('...') / 中文引号
  let m = s.match(/document\.write\s*\(\s*["'“”‘’]([^"'“”‘’]*)["'“”‘’]\s*\)/);
  if (!m) m = s.match(/["'“]([^"'“”‘’]+)["'”]/);
  if (!m) m = [null, s];
  return m[1]
    .replace(/\\n/g, ' ')
    .replace(/\\"/g, '"')
    .replace(/<[^>]+>/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

async function getCopy() {
  let last = '';
  for (let i = 0; i < 3; i++) {
    try {
      const res = await fetch(API, { signal: AbortSignal.timeout(20000) });
      if (!res.ok) continue;
      const text = extract(await res.text());
      if (text) {
        last = text;
        if (text.length <= MAX_LEN) return text;
        // 超长则截断在标点处，尽量不切词
        const cut = text.slice(0, MAX_LEN);
        const punct = cut.search(/[，。！？、；：,.!?;:]$/);
        return punct === MAX_LEN - 1 ? cut.slice(0, -1) : cut;
      }
    } catch (e) {
      last = '';
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  return last || '今日份的分享';
}

module.exports = { getCopy, extract };

if (require.main === module) {
  getCopy().then((t) => console.log(t, `(${t.length}字)`));
}
