/**
 * 从随机视频接口下载 mp4，下载后做可用性检测：
 *   1) 出现清晰人脸  -> 丢弃
 *   2) 均匀抽 10 帧中任意一帧含文字 -> 丢弃（不限背景）
 * 重新请求下一个视频，直到拿到合格素材。返回通过校验的本地路径。
 */
const fs = require('fs');
const path = require('path');
const { spawn } = require('child_process');
const { pipeline } = require('stream/promises');

const API = process.env.VIDEO_API || 'https://api.qzqi.com/api/v1/Randclip?id=HeiSi&type=mp4';
const DIR = path.resolve(__dirname, '../videos');
const VIDEO_CHECK = path.resolve(__dirname, 'face_check.py');
const MAX_TRY = Number(process.env.MAX_FETCH_TRY || 15); // 最多换几次

const log = (...a) => console.log(...a);

async function fetchOnce() {
  const res = await fetch(API, { redirect: 'follow', signal: AbortSignal.timeout(120000) });
  if (!res.ok) throw new Error(`下载失败 HTTP ${res.status}`);
  const file = path.join(DIR, `${Date.now()}_${Math.random().toString(36).slice(2, 7)}.mp4`);
  await pipeline(res.body, fs.createWriteStream(file));
  const size = fs.statSync(file).size;
  if (size < 20 * 1024) throw new Error(`文件过小(${size}B)，疑似失败`);
  return file;
}

/** 视频可用性检测（人脸 + 文字画面占比），返回 {faces, text, code, info} */
function videoCheck(file) {
  return new Promise((resolve) => {
    const p = spawn('python3', [VIDEO_CHECK, file], { stdio: ['ignore', 'pipe', 'ignore'] });
    let out = '';
    p.stdout.on('data', (d) => (out += d));
    p.on('close', (code) => {
      let info = {};
      try { info = JSON.parse(out.trim().split('\n').pop()); } catch {}
      resolve({ code, faces: info.faces === true, text: info.text === true, info });
    });
    p.on('error', (e) => resolve({ code: -1, faces: false, text: false, info: { reason: String(e) } }));
  });
}

async function fetchVideo() {
  fs.mkdirSync(DIR, { recursive: true });
  for (let i = 1; i <= MAX_TRY; i++) {
    let file = null;
    try {
      file = await fetchOnce();
      log(`[下载 ${i}/${MAX_TRY}] ${path.basename(file)} (${(fs.statSync(file).size / 1024 / 1024).toFixed(2)}MB)`);
    } catch (e) {
      log(`[下载 ${i}/${MAX_TRY}] 失败: ${e.message}`);
      await new Promise((r) => setTimeout(r, 2000));
      continue;
    }

    const r = await videoCheck(file);
    if (r.code === 0) {
      log(`[可用性检测] 通过 ✅ 采样${r.info.sampled || '?'}帧，最高人脸分 ${r.info.max_score ?? '-'}`);
      return file;
    }
    if (r.code === 1) {
      if (r.faces) {
        log(`[可用性检测] ❌ 发现清晰人脸（命中${r.info.hit_frames}帧，分${r.info.max_score}，占比${r.info.max_ratio}），换下一个`);
      }
      if (r.text) {
        log(`[可用性检测] ❌ 含文字画面（抽${r.info.text_sampled}帧，命中${r.info.text_hit_frames}帧），换下一个`);
      }
      if (!r.faces && !r.text) log('[可用性检测] ❌ 未通过，换下一个');
      try { fs.unlinkSync(file); } catch {}
      continue;
    }
    log(`[可用性检测] 校验异常(${r.code})，换下一个`);
    try { fs.unlinkSync(file); } catch {}
  }
  throw new Error(`连续 ${MAX_TRY} 次未取得合格视频，请稍后重试`);
}

module.exports = { fetchVideo };

if (require.main === module) {
  fetchVideo().then((p) => console.log(p)).catch((e) => { console.error(e.message); process.exit(1); });
}
