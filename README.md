# douyin-bot

抖音自动发布脚本 + **公版文学 2.5D 动态漫**视频生成流水线（竖屏 1080×1920 / 30fps）。

## 目录

```
src/                        抖音自动发布（Playwright）
  publish.js                上传/剪辑/填标题/封面/发布 主流程
  fetchVideo.js, processVideo.js, getCopy.js
  login.js, debug.js, check.js, smoke.js, face_check.py
src/motioncomic/            2.5D 动态漫生成流水线（Python）
  gen_images.py             读 story.json → Agnes 生图 API → img/<id>.png
  gen_depth.py              调免费 HF Space（Depth-Anything-V2）→ depth/<id>.png
  parallax.py               深度视差渲染器：引导滤波精修深度 + 3 层硬分层 + 逐层仿射运镜
  build.py                  配音(edge-tts) / 字幕(ASS) / 时间线 / 多进程分镜渲染 / xfade / BGM / loudnorm / 封装
  agnes.ps1                 Agnes HTTP 封装（PowerShell/.NET HttpClient）
  agnes.key                 不提交；请用环境变量 AGNES_API_KEY 或自行创建
demo/kongyiji/              《孔乙己》demo（单层 zoompan 运镜 + 视差渲染器均可用）
demo/liaozhai/              《聊斋志异·山市》demo（14 镜全部深度视差）
  story.json                分镜脚本：旁白、生图提示词、运镜/调色/焦点、视差参数
  img/ depth/ audio/        插画、深度图、配音与词级时间戳（已提交）
  out/                      成片 mp4、封面、音频试听（已提交）
  build/                    单镜与中间产物（不提交，可重生成）
  README.md                 该片的流水线、参数与重新生成命令
```

## 快速开始（动态漫）

```powershell
# 依赖：ffmpeg/ffprobe、Python 3 + edge-tts requests numpy pillow opencv-python；Agnes key 放 src/motioncomic/agnes.key 或环境变量 AGNES_API_KEY

python src/motioncomic/gen_images.py demo/liaozhai/story.json      # 生图（已存在跳过）
python src/motioncomic/gen_depth.py  demo/liaozhai/story.json --workers 2   # 深度图
python src/motioncomic/build.py      demo/liaozhai/story.json      # 配音 → 视差分镜 → 转场 → 混音 → mp4
```

详细说明见 [`demo/liaozhai/README.md`](demo/liaozhai/README.md)、[`demo/kongyiji/README.md`](demo/kongyiji/README.md)。

## 两个成片

| 作品 | 成片 | 时长 | 说明 |
|---|---|---|---|
| 鲁迅《孔乙己》 | `demo/kongyiji/out/kongyiji_demo.mp4` | 71.2s | 11 镜，zoompan 运镜 |
| 蒲松龄《聊斋志异·山市》 | `demo/liaozhai/out/liaozhai_shanshi_demo.mp4` | 82.6s | 14 镜，全部竖屏深度视差 |

## 合规提示

- 原著均为公有领域作品，片头/角标/片尾署名作者，片尾标注「本片画面由 AI 辅助生成」。
- 发布到抖音时需在发布页勾选 **AI 生成内容标识**。
- 生成所用通道（Agnes 免费档、edge-tts、Hugging Face 公共 Space）的可用性与商用授权请自行确认。
- `src/` 下的抖音发布脚本依赖本机 `profile/` 登录态，请勿提交 `profile/`、`agnes.key` 等敏感文件。
