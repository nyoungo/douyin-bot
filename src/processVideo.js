/**
 * 视频二次剪辑（明显重剪 + 去重向）
 *   随机镜像翻转 -> 更明显的裁切/构图变化 -> 随机风格调色(暖/冷/鲜艳/胶片/哑光)
 *   -> 锐化/胶片颗粒/暗角/可选电影黑边 -> 改帧率 -> 变速
 *   全程按原顺序连续处理，不分段、不乱序，保证画面和声音流畅连贯。
 * 保留原声，随变速做 atempo 同步。
 *
 * 环境变量:
 *   VIDEO_EDIT=0   关闭剪辑（默认开启）
 *   VIDEO_CRF      指定 x264 CRF（默认随机 20~23）
 *
 * 用法:
 *   const { processVideo } = require('./processVideo');
 *   const out = await processVideo(input, { deleteSource: true });
 */
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const EDIT = process.env.VIDEO_EDIT !== '0';

const log = (...a) => console.log('[剪辑]', ...a);
const rnd = (a, b) => a + Math.random() * (b - a);
const pick = (a) => a[Math.floor(Math.random() * a.length)];
const even = (n) => Math.max(2, Math.floor(n / 2) * 2);

function run(cmd, args, timeoutMs = 240000) {
  return new Promise((resolve, reject) => {
    const p = spawn(cmd, args, { stdio: ['ignore', 'ignore', 'pipe'] });
    let err = '';
    p.stderr.on('data', (d) => {
      err += d;
      if (err.length > 20000) err = err.slice(-20000);
    });
    const timer = setTimeout(() => {
      try { p.kill('SIGKILL'); } catch {}
      reject(new Error(`${cmd} 超时`));
    }, timeoutMs);
    p.on('error', (e) => { clearTimeout(timer); reject(e); });
    p.on('close', (code) => {
      clearTimeout(timer);
      if (code === 0) resolve();
      else reject(new Error(`${cmd} 退出码 ${code}: ${err.split('\n').filter(Boolean).slice(-5).join(' | ')}`));
    });
  });
}

function ffprobe(file) {
  return new Promise((resolve, reject) => {
    const p = spawn('ffprobe', [
      '-v', 'error', '-show_entries',
      'stream=codec_type,width,height,r_frame_rate:format=duration',
      '-of', 'json', file,
    ]);
    let out = '';
    p.stdout.on('data', (d) => (out += d));
    p.on('error', reject);
    p.on('close', (code) => {
      if (code !== 0) return reject(new Error('ffprobe 失败'));
      try { resolve(JSON.parse(out)); } catch (e) { reject(e); }
    });
  });
}

async function probe(file) {
  const j = await ffprobe(file);
  const streams = j.streams || [];
  const v = streams.find((s) => s.codec_type === 'video') || {};
  const hasAudio = streams.some((s) => s.codec_type === 'audio');
  const [num, den] = String(v.r_frame_rate || '25/1').split('/').map(Number);
  const fps = den ? num / den : 25;
  const duration = Number((j.format && j.format.duration) || v.duration || 0);
  return {
    width: Number(v.width) || 0,
    height: Number(v.height) || 0,
    fps: fps > 0 ? fps : 25,
    duration,
    hasAudio,
  };
}

// 明显的风格调色预设（配合随机强度）
const COLOR_PRESETS = [
  {
    name: '暖调',
    filters: () => [
      `colorbalance=rs=${rnd(0.10, 0.18).toFixed(3)}:gs=${rnd(0.02, 0.06).toFixed(3)}:bs=${rnd(-0.14, -0.08).toFixed(3)}`,
      `eq=contrast=${rnd(1.04, 1.10).toFixed(3)}:saturation=${rnd(1.08, 1.20).toFixed(3)}:brightness=${rnd(0.0, 0.03).toFixed(3)}`,
    ],
  },
  {
    name: '冷调',
    filters: () => [
      `colorbalance=rs=${rnd(-0.12, -0.07).toFixed(3)}:gs=${rnd(0.0, 0.03).toFixed(3)}:bs=${rnd(0.10, 0.17).toFixed(3)}`,
      `eq=contrast=${rnd(1.04, 1.10).toFixed(3)}:saturation=${rnd(0.98, 1.10).toFixed(3)}`,
    ],
  },
  {
    name: '鲜艳',
    filters: () => [
      `eq=contrast=${rnd(1.10, 1.18).toFixed(3)}:saturation=${rnd(1.25, 1.45).toFixed(3)}:gamma=${rnd(0.96, 1.02).toFixed(3)}`,
      `hue=s=1.0`,
    ],
  },
  {
    name: '胶片',
    box: true,
    filters: () => [
      'curves=preset=medium_contrast',
      `eq=saturation=${rnd(0.78, 0.90).toFixed(3)}:contrast=${rnd(1.05, 1.12).toFixed(3)}`,
      `colorbalance=rs=${rnd(0.04, 0.09).toFixed(3)}:bs=${rnd(-0.08, -0.03).toFixed(3)}`,
    ],
  },
  {
    name: '哑光',
    filters: () => [
      'curves=all=\'0/0.07 0.25/0.28 0.5/0.51 0.75/0.75 1/0.94\'',
      `eq=saturation=${rnd(0.85, 0.98).toFixed(3)}:contrast=${rnd(0.96, 1.02).toFixed(3)}`,
      `colorbalance=rs=${rnd(-0.04, 0.04).toFixed(3)}:bs=${rnd(-0.04, 0.06).toFixed(3)}`,
    ],
  },
  {
    name: '青橙',
    filters: () => [
      `colorbalance=rs=${rnd(0.08, 0.15).toFixed(3)}:bs=${rnd(-0.12, -0.06).toFixed(3)}` +
        `:rm=${rnd(0.02, 0.06).toFixed(3)}:bm=${rnd(-0.08, -0.03).toFixed(3)}`,
      `eq=contrast=${rnd(1.06, 1.14).toFixed(3)}:saturation=${rnd(1.05, 1.18).toFixed(3)}`,
    ],
  },
];

/** 生成一次随机风格参数 */
function makeStyle(w, h) {
  // 更明显的裁切/推近：4% ~ 11%
  const zoom = rnd(0.04, 0.11);
  const cw = Math.min(even(w * (1 - zoom)), even(w));
  const ch = Math.min(even(h * (1 - zoom)), even(h));
  const x = Math.round((w - cw) * rnd(0, 1));
  const y = Math.round((h - ch) * rnd(0, 1));
  const preset = pick(COLOR_PRESETS);
  return {
    cw, ch, x, y,
    targetW: even(w),
    targetH: even(h),
    flip: Math.random() < 0.5,
    preset,
    bright: rnd(-0.03, 0.03),
    gamma: rnd(0.96, 1.04),
    sharp: rnd(0.6, 1.3),
    noise: Math.round(rnd(6, 14)),
    vignette: Math.random() < 0.5,
    letterbox: !!preset.box || Math.random() < 0.15,
    // 整体微变速（保持原顺序连续播放）
    speed: pick([0.95, 0.98, 1.0, 1.02, 1.05]),
  };
}

function styleFilters(s) {
  const f = [
    `crop=${s.cw}:${s.ch}:${s.x}:${s.y}`,
    `scale=${s.targetW}:${s.targetH}:flags=bicubic`,
  ];
  if (s.flip) f.push('hflip');
  f.push(...s.preset.filters());
  f.push(`eq=brightness=${s.bright.toFixed(3)}:gamma=${s.gamma.toFixed(3)}`);
  f.push(`unsharp=5:5:${s.sharp.toFixed(2)}:5:5:0`);
  f.push(`noise=alls=${s.noise}:allf=t+u`);
  if (s.vignette) f.push('vignette=PI/4.2');
  if (s.letterbox) {
    f.push('drawbox=x=0:y=0:w=iw:h=ih*0.07:color=black:t=fill');
    f.push('drawbox=x=0:y=ih*0.93:w=iw:h=ih*0.07:color=black:t=fill');
  }
  f.push('setsar=1');
  return f;
}

function encodeArgs(hasAudio, crf) {
  const gop = Math.round(rnd(40, 90));
  const args = [
    '-c:v', 'libx264', '-preset', 'medium', '-crf', String(crf),
    '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-g', String(gop),
  ];
  if (hasAudio) args.push('-c:a', 'aac', '-b:a', '160k', '-ar', '44100');
  else args.push('-an');
  args.push('-map_metadata', '-1', '-movflags', '+faststart');
  return args;
}

function chooseFps(srcFps) {
  const cands = [24, 25, 30].filter((f) => Math.abs(f - srcFps) > 0.5);
  return cands.length ? pick(cands) : 25;
}

async function singlePass(input, out, p, style, outFps, crf) {
  const vf = [...styleFilters(style), `setpts=PTS/${style.speed.toFixed(4)}`, `fps=${outFps}`].join(',');
  const args = ['-y', '-i', input, '-vf', vf, '-map', '0:v:0'];
  if (p.hasAudio) args.push('-af', `atempo=${style.speed.toFixed(4)}`, '-map', '0:a:0');
  args.push(...encodeArgs(p.hasAudio, crf));
  args.push(out);
  await run('ffmpeg', args);
}

async function processVideo(input, opts = {}) {
  if (!EDIT) return input;
  if (!input || !fs.existsSync(input)) return input;

  let out = null;
  try {
    const p = await probe(input);
    if (!p.width || !p.height) throw new Error('无法读取分辨率');

    const style = makeStyle(p.width, p.height);
    const outFps = chooseFps(p.fps);
    const crf = process.env.VIDEO_CRF ? Number(process.env.VIDEO_CRF) : Math.round(rnd(20, 23));

    const base = path.basename(input, path.extname(input));
    out = path.join(path.dirname(input), `${base}_edit_${Math.random().toString(36).slice(2, 7)}.mp4`);

    const desc = `风格=${style.preset.name}${style.flip ? '+镜像' : ''}${style.letterbox ? '+黑边' : ''}` +
      `, 变速=${style.speed}`;
    await singlePass(input, out, p, style, outFps, crf);
    log(`剪辑完成：${p.duration.toFixed(1)}s -> ${desc}, ${outFps}fps, crf=${crf}`);

    const size = fs.statSync(out).size;
    if (size < 10 * 1024) throw new Error(`输出过小(${size}B)`);
    log(`${path.basename(out)} (${(size / 1024 / 1024).toFixed(2)}MB)`);

    if (opts.deleteSource) {
      try { fs.unlinkSync(input); } catch {}
    }
    return out;
  } catch (e) {
    log('处理失败，改用原视频:', e.message);
    if (out) { try { fs.existsSync(out) && fs.unlinkSync(out); } catch {} }
    return input;
  }
}

module.exports = { processVideo };

if (require.main === module) {
  const file = process.argv[2];
  if (!file) {
    console.error('用法: node src/processVideo.js <video.mp4>');
    process.exit(1);
  }
  processVideo(file)
    .then((p) => console.log(p))
    .catch((e) => { console.error(e.message); process.exit(1); });
}
