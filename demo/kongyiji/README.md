# 公版小说 2.5D 动态漫 Demo —《孔乙己》

**成片**：`out/kongyiji_demo.mp4`

| 项目 | 值 |
|---|---|
| 规格 | 1080×1920 竖屏 · 30fps · H.264 + AAC-LC 立体声 48kHz 192kbps |
| 音频自检 | `out/audio_preview.mp3`（前 25 秒纯音频）、`build/waveform_small.jpg`（波形图） |
| 时长 / 大小 | 71.2s / 31.2MB（3.7 Mbps） |
| 响度 | −14.8 LUFS，真峰值 −0.9 dBFS |
| 封面 | `out/cover.jpg` |
| 字幕 | `build/subs.ass`（楷体，按 TTS 词级时间戳对齐） |
| 预览拼图 | `build/preview_sheet.jpg` |

**原著**：鲁迅《孔乙己》（1919，《呐喊》）。作者 1936 年逝世，著作财产权保护期已届满，属公有领域。
**合规标注**：片尾已标注「原著 · 鲁迅《孔乙己》 / 本片画面由 AI 辅助生成 / 2.5D 动态漫 · 公版文学」。发布到抖音时需在发布页勾选 **AI 生成内容标识**。

## 流水线

```
story.json（选段 + 分镜 + 生图提示词）
   │
   ├─ gen_images.py ──► Agnes 生图 API（agnes-image-2.5-flash，免费档）
   │                      └─ img/<id>.png（11 张，736×1312）
   │
   └─ build.py
        ├─ 1. edge-tts 配音（zh-CN-YunyangNeural, rate −8%, pitch −2Hz）+ 词级时间戳
        ├─ 2. 时间线：镜头时长 = 前导 0.35s + 语音实际时长 + 尾留 0.70s
        ├─ 3. ASS 字幕：按词边界均衡断句（≤13 字），标题/片尾/角标样式
        ├─ 4. 每镜 zoompan 2.5D 运镜（推/拉/横移/纵移/俯冲）+ 调色 + 暗角 + 胶片颗粒
        ├─ 5. xfade 叠化 0.6s + 烧录字幕
        ├─ 6. 纯 Python 合成 D 羽调式拨弦 BGM（无外部素材）+ 两遍 loudnorm 混音
        └─ 7. 封装 mp4 + 抽取封面
```

各镜头运镜/色调/焦点在 `story.json` 中配置（`motion` / `grade` / `focus`）。

## 目录

```
demo/kongyiji/
  story.json          分镜脚本（唯一需要手工编辑的输入）
  img/                11 张 AI 插画
  audio/              edge-tts 配音 mp3 + 词级时间戳 json
  build/              subs.ass、video.mp4（无声）、preview_sheet.jpg
  out/                kongyiji_demo.mp4、cover.jpg
src/motioncomic/
  gen_images.py       读 story.json → 调 Agnes 生图 → 下载到 img/
  agnes.ps1           Agnes HTTP 封装（PowerShell/.NET）
  agnes.key           API Key（也可用环境变量 AGNES_API_KEY）
  build.py            配音/字幕/运镜/转场/混音/封装
```

## 重新生成

```powershell
# 1) 重新生图（已存在会跳过；--force 强制重画；--only s01,s02 只重画指定镜头）
python src/motioncomic/gen_images.py demo/kongyiji/story.json

# 2) 出片（--skip-tts 复用已有配音；REBUILD_SHOTS=1 重渲染分镜；REBUILD_XFADE=1 重跑合成）
python src/motioncomic/build.py demo/kongyiji/story.json --skip-tts
```

## 注意事项

- **本机网络**：当前 Windows 机器上 node/python 的 HTTPS 访问 `apihub.agnes-ai.com` 会超时，所以 HTTP 走 `agnes.ps1`（PowerShell / .NET HttpClient）；Linux 服务器上可直接用 `fetch`/`requests`。
- **免费额度**：Agnes 图片接口对免费用户有速率限制，并发 4 时偶发 `429 / rate limit`，等待后重试即可（本次 11 张中 1 张触发，30s 后补生成成功）。
- **画质**：生图返回 736×1312，经 lanczos 放大到 2160×3840 再 zoompan 输出 1080×1920；如需更锐，可改用支持更高分辨率/图生图的付费档或本地模型。
- **配音**：edge-tts 免费、词级时间戳好用，但属于非官方接口，商用授权存疑；正式商用建议换 CosyVoice2 / IndexTTS / Kokoro 等开源模型。
- **动态程度**：当前是单层图片运镜（推拉摇移 + 叠化 + 颗粒），属于动态漫里最轻的一档；后续可加深度视差分层，或对关键镜头用 agnes-video 图生视频（你提到排队久，暂未使用）。
- **发布**：还没调用 `src/publish.js`；需要登录态就绪后，把 `out/kongyiji_demo.mp4`、标题、话题、封面接进任务队列再发。
