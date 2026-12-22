# 公版小说 2.5D 动态漫 Demo —《聊斋志异·山市》

**成片**：`out/liaozhai_shanshi_demo.mp4`

| 项目 | 值 |
|---|---|
| 规格 | 1080×1920 竖屏 · 30fps · H.264 High + AAC-LC 立体声 48kHz 192kbps |
| 时长 / 大小 | 82.6s / 36.9MB（3.7 Mbps） |
| 响度 | −14.5 LUFS，真峰值 −1.0 dBFS（两遍 loudnorm） |
| 封面 | `out/cover.jpg`（1080×1920） |
| 字幕 | `build/subs.ass`（楷体，按标点断句 + TTS 词级时间戳对齐） |
| 音频自检 | `out/audio_preview.mp3`（25s 纯音频）、`build/waveform_small.jpg` |
| 预览拼图 | `build/preview_sheet.jpg`（14 镜） |

**原著**：蒲松龄《聊斋志异·山市》（约 1707 年成书）。作者 1715 年逝世，著作财产权保护期早已届满，属公有领域；全文 314 字，本片 12 段旁白一字未改。
**合规标注**：片头标「蒲松龄《聊斋志异》· 山市」，正文角标「蒲松龄《聊斋志异·山市》」，片尾标「原著 · 蒲松龄《聊斋志异·山市》 / 本片画面由 AI 辅助生成 / 2.5D 动态漫 · 公版文学」。发布到抖音时需在发布页勾选 **AI 生成内容标识**。

## 本版新增：竖屏深度视差（2.5D）

相比《孔乙己》demo 的单层 zoompan 运镜，本片每个镜头都有一张 AI 深度图，按真实景深分层做视差位移：

```
标准插画 (736×1312, 14 张)          Depth-Anything-V2 深度图 (14 张, 免费 HF Space)
        │                                      │
        └──────────────► parallax.py ◄─────────┘
                          1. guided_filter 精修深度（r=6, eps=1e-3）→ 边缘贴合物体轮廓，消除软光晕
                          2. 按阈值 [0.22, 0.50] 硬分 3 层：前景 / 中景 / 远景
                             远景层补绘被前景遮挡的区域（不透明底板，避免黑边）
                          3. 每层独立仿射位移：
                               层位移系数 = 1 − 该层平均深度  → 近景动得多、远景动得少 = 真实视差
                          4. 逐帧 1080×1920 合成 → 调色 + 暗角 + 颗粒 → x264
```

- `story.json` 的 `parallax` 段控制强度：`dolly 0.17`（推拉幅度）、`drift [0.017, 0.012]`（横/纵向漂移）、`thresholds "0.22,0.50"`。
- 14 镜全部启用视差（标题、12 段正文、片尾）；每帧渲染约 0.6s，8 进程并行渲染全部镜头约 5.5 分钟。
- 运镜预设：`push_in / pull_out / zoom_in / zoom_out / pan_left / pan_right / tilt_up / tilt_down / diag_up / diag_down / hold`，由 `story.json` 每镜的 `motion` 指定或自动匹配。

## 流水线

```
story.json（选段 + 分镜 + 运镜/调色/焦点 + 生图提示词）
   │
   ├─ gen_images.py ──► Agnes 生图 API（agnes-image-2.5-flash，免费档）
   │                      └─ img/<id>.png（14 张，736×1312）
   │
   ├─ gen_depth.py ───► HF Space（inaturtle/depth-anything-v2-demo，免费 GPU）
   │                      └─ depth/<id>.png（14 张灰度深度，亮=近）
   │
   └─ build.py
        ├─ 1. edge-tts 配音（zh-CN-YunyangNeural, rate −2%, pitch −3Hz）+ 词级时间戳
        ├─ 2. 时间线：镜头时长 = 前导 0.30s + 语音实际时长 + 尾留 0.60s；叠化 0.5s
        ├─ 3. ASS 字幕：标点感知动态规划断句（≤13 字/行），按词级时间戳对齐
        ├─ 4. 每镜视差渲染（有 depth/*.png 走 parallax.py，无则回退 zoompan）+ 调色 + 暗角 + 颗粒
        ├─ 5. xfade 叠化 0.5s + 烧录字幕
        ├─ 6. 纯 Python 合成 D 羽调式拨弦 BGM（无外部素材）+ 两遍 loudnorm 混音
        └─ 7. 封装 mp4（H.264 copy + AAC 48kHz 立体声 192k，faststart）+ 抽取封面
```

## 目录

```
demo/liaozhai/
  story.json          分镜脚本（唯一需要手工编辑的输入）
  img/                14 张 AI 插画（736×1312）
  depth/              14 张灰度深度图（736×1312）
  audio/              edge-tts 配音 mp3 + 词级时间戳 json
  build/              shot_*.mp4（单镜）、subs.ass、video.mp4（无声）、mix.wav、preview_sheet.jpg
  out/                liaozhai_shanshi_demo.mp4、cover.jpg、audio_preview.mp3
src/motioncomic/
  gen_images.py       读 story.json → 调 Agnes 生图 → 下载到 img/
  gen_depth.py        调 HF Space 生成深度图 → depth/（colormap 逆变换还原灰度）
  parallax.py         深度视差渲染器（引导滤波 + 3 层仿射运镜），可单独 CLI 预览
  build.py            配音/字幕/时间线/分镜并行渲染/转场/混音/封装
  agnes.ps1            Agnes HTTP 封装（PowerShell/.NET）
  agnes.key           API Key（也可用环境变量 AGNES_API_KEY）
```

## 重新生成

```powershell
# 1) 生图（已存在会跳过；--force 强制重画；--only s01,s02 只重画指定镜头）
python src/motioncomic/gen_images.py demo/liaozhai/story.json
python src/motioncomic/gen_images.py demo/liaozhai/story.json --only s10,s11,s12,end

# 2) 生成深度图（已存在会跳过；--force / --only / --workers）
python src/motioncomic/gen_depth.py demo/liaozhai/story.json --workers 2

# 3) 出片（--skip-tts 复用已有配音；REBUILD_SHOTS=1 重渲染分镜；REBUILD_XFADE=1 重跑合成；SHOT_WORKERS=8 并行进程数）
$env:REBUILD_SHOTS="1"; python src/motioncomic/build.py demo/liaozhai/story.json --skip-tts

# 单独预览某张图的视差效果（输出前/中/后 3 帧 jpg）
python src/motioncomic/parallax.py --image demo/liaozhai/img/s05.png --depth demo/liaozhai/depth/s05.png --motion zoom_out --focus 0.5,0.45 --grade warm --preview
```

## 注意事项

- **深度图来源**：官方 `depth-anything/Depth-Anything-V2` Space 用 ZeroGPU，匿名调用很快触发配额限制（返回 `event: error, data: null`）。改用社区 Space `inaturtle/depth-anything-v2-demo`（同一模型，输出为伪彩色可视化的深度图），用固定 33 点 colormap 逆变换还原灰度；与官方 Space 原始灰度深度对比 **Pearson r = 0.995，线性残差 ≈ 0.03**。若该 Space 失效，可用 `--space` 换其它 HF Space，或改用其它 colormap 逆变换。
- **视差伪影**：深度图主体周围有软光晕，必须先用 guided filter 把深度边缘吸附到 RGB 边缘再分层，且阈值不能切进光晕（默认 `0.22,0.50`）；远景层必须不透明并补全被遮挡区域，否则位移露底会出现黑边/空洞。
- **Agnes 免费档限流**：图片接口并发 4 时部分请求返回 `429 / rate limit for free users`，串行间隔 ~30s 重试即可（本次 14 张中 s10–s12、end 4 张首次失败，补生成成功）。
- **运镜幅度**：`parallax.dolly 0.17` + `drift [0.017, 0.012]` 是偏克制的幅度，既能看出前后景相对位移，又不会把 736×1312 的源图拉糊；如需更强立体感可上调到 `dolly 0.22 / drift [0.022, 0.016]` 后重跑 `REBUILD_SHOTS=1`。
- **片尾排版**：`build.py` 的 `end_lines[0]` 会按字数自动算字号（≤70，且保证不超出画面左右安全区）；`story.json` 也可写 `{"text": "...", "fs": 56}` 手动指定字号。
- **配音**：edge-tts 免费、词级时间戳好用，但属于非官方接口，商用授权存疑；正式商用建议换 CosyVoice2 / IndexTTS / Kokoro 等开源模型。
- **发布**：还没调用 `src/publish.js`；需要登录态就绪后，把 `out/liaozhai_shanshi_demo.mp4`、标题、话题、封面接进任务队列再发。
