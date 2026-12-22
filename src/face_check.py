#!/usr/bin/env python3
"""
视频可用性检测：
  1) 人脸检测：出现"清晰人脸"即判定不合格（退出码 1）。
  2) 文字检测：均匀抽取 10 帧，任意一帧含文字即判定不合格（退出码 1），不限背景。
用法: python3 face_check.py /path/video.mp4
退出码: 0=通过  1=含清晰人脸或文字画面过多  2=处理失败
"""
import json
import os
import sys

import cv2
import numpy as np
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(BASE_DIR, '..', 'models', 'blaze_face_short_range.tflite')

MIN_SCORE = float(os.getenv('FACE_MIN_SCORE', '0.5'))   # 检测置信度
MIN_RATIO = float(os.getenv('FACE_MIN_RATIO', '0.04'))  # 人脸宽 / 画面宽，低于此视为过小/模糊
MAX_FRAMES = int(os.getenv('FACE_MAX_FRAMES', '24'))     # 最多抽帧数
SAMPLE_FPS = float(os.getenv('FACE_SAMPLE_FPS', '2.0'))  # 抽帧频率

# ---- 文字画面检测参数（DBNet / PP-OCRv4 文本检测模型）----
TEXT_MODEL = os.path.join(BASE_DIR, '..', 'models', 'ch_PP-OCRv4_det_infer.onnx')
TEXT_MAX_SIDE = int(os.getenv('TEXT_MAX_SIDE', '736'))           # 推理时最长边缩放尺寸
TEXT_PROB_THRESHOLD = float(os.getenv('TEXT_PROB_THRESHOLD', '0.3'))  # 概率图阈值
TEXT_MIN_AREA = int(os.getenv('TEXT_MIN_AREA', '50'))            # 最小文字区域面积(px)，过滤零星噪点
TEXT_SAMPLE_FRAMES = int(os.getenv('TEXT_SAMPLE_FRAMES', '10'))  # 均匀抽取帧数，命中任意一帧即不可用
TEXT_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
TEXT_STD = np.array([0.229, 0.224, 0.225], np.float32)


def build_detector():
    opts = vision.FaceDetectorOptions(
        base_options=mp_python.BaseOptions(model_asset_path=os.path.abspath(MODEL)),
        running_mode=vision.RunningMode.IMAGE,
        min_detection_confidence=MIN_SCORE,
    )
    return vision.FaceDetector.create_from_options(opts)


def build_text_net():
    model = os.path.abspath(TEXT_MODEL)
    if not os.path.exists(model):
        raise RuntimeError(f'缺少文字检测模型: {model}')
    return cv2.dnn.readNetFromONNX(model)


def sample_frames(path, max_frames=MAX_FRAMES, fps=SAMPLE_FPS):
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError('无法打开视频')
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 25
    if total <= 0:
        # 未知长度时按顺序读取
        step, frames, buf = 1, 0, []
        while frames < max_frames * 30:
            ok, fr = cap.read()
            if not ok:
                break
            if frames % 30 == 0:
                buf.append(fr)
                if len(buf) >= max_frames:
                    break
            frames += 1
        cap.release()
        return buf

    stride = max(1, int(round(src_fps / max(fps, 0.1))))
    idxs = list(range(0, total, stride))
    if len(idxs) > max_frames:  # 均匀取样
        step = len(idxs) / max_frames
        idxs = [idxs[int(i * step)] for i in range(max_frames)]
    out = []
    for i in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, fr = cap.read()
        if ok:
            out.append(fr)
    cap.release()
    return out


def sample_uniform_frames(path, n=TEXT_SAMPLE_FRAMES):
    """整段视频按帧号均匀抽取 n 帧。"""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError('无法打开视频')
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if total <= 0:
        buf = []
        while True:
            ok, fr = cap.read()
            if not ok:
                break
            buf.append(fr)
        cap.release()
        if not buf:
            return []
        if len(buf) <= n:
            return buf
        return [buf[int(i * (len(buf) - 1) / max(1, n - 1))] for i in range(n)]
    idxs = sorted({int(round(i * (total - 1) / max(1, n - 1))) for i in range(n)})
    out = []
    for i in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, fr = cap.read()
        if ok:
            out.append(fr)
    cap.release()
    return out


def detect_text(frame, net):
    """单帧文字检测，返回 {text: bool, area: int}（area 为最大文字连通块面积）。"""
    h, w = frame.shape[:2]
    scale = TEXT_MAX_SIDE / max(h, w)
    nh = max(32, int(round(h * scale / 32)) * 32)
    nw = max(32, int(round(w * scale / 32)) * 32)
    im = cv2.resize(frame, (nw, nh))[:, :, ::-1].astype(np.float32) / 255.0
    im = (im - TEXT_MEAN) / TEXT_STD
    net.setInput(im.transpose(2, 0, 1)[None, ...])
    prob = net.forward()[0, 0]

    mask = (prob > TEXT_PROB_THRESHOLD).astype(np.uint8)
    if not mask.any():
        return {'text': False, 'area': 0}
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    max_area = max(int(stats[i, cv2.CC_STAT_AREA]) for i in range(1, n))
    return {'text': max_area >= TEXT_MIN_AREA, 'area': max_area}


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else ''
    if not path or not os.path.exists(path):
        print(json.dumps({'ok': False, 'reason': 'file-not-found'}))
        return 2
    try:
        detector = build_detector()
        frames = sample_frames(path)
        if not frames:
            print(json.dumps({'ok': False, 'reason': 'no-frames'}))
            return 2

        # 1) 人脸检测
        worst = {'score': 0.0, 'ratio': 0.0, 'index': -1}
        hits = 0
        for i, fr in enumerate(frames):
            h, w = fr.shape[:2]
            rgb = cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            res = detector.detect(mp_img)
            frame_hit = False
            for det in (res.detections or []):
                score = det.categories[0].score if det.categories else 0.0
                bb = det.bounding_box
                ratio = bb.width / w if w else 0
                if score > worst['score'] or ratio > worst['ratio']:
                    worst = {'score': round(float(score), 3), 'ratio': round(float(ratio), 3), 'index': i}
                if score >= MIN_SCORE and ratio >= MIN_RATIO:
                    frame_hit = True
            if frame_hit:
                hits += 1

        clear_face = hits > 0

        # 2) 文字画面检测（仅在人脸通过时进行）：均匀抽取 10 帧，任意一帧含文字即判定不可用
        text_frames = sample_uniform_frames(path) if not clear_face else []
        text_hits = 0
        text_max_area = 0
        if text_frames:
            net = build_text_net()
            for fr in text_frames:
                r = detect_text(fr, net)
                if r['area'] > text_max_area:
                    text_max_area = r['area']
                if r['text']:
                    text_hits += 1

        text_bad = (not clear_face) and text_hits > 0
        ok = not clear_face and not text_bad
        print(json.dumps({
            'ok': ok,
            'faces': clear_face,
            'text': text_bad,
            'hit_frames': hits,
            'text_hit_frames': text_hits,
            'text_sampled': len(text_frames),
            'text_ratio': round(text_hits / len(text_frames), 3) if text_frames else 0,
            'sampled': len(frames),
            'max_score': worst['score'],
            'max_ratio': worst['ratio'],
            'text_max_area': text_max_area,
            'thresholds': {
                'score': MIN_SCORE, 'ratio': MIN_RATIO,
                'text_prob': TEXT_PROB_THRESHOLD, 'text_min_area': TEXT_MIN_AREA,
                'text_sample_frames': TEXT_SAMPLE_FRAMES,
            },
        }, ensure_ascii=False))
        return 0 if ok else 1
    except Exception as e:
        print(json.dumps({'ok': False, 'reason': str(e)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    sys.exit(main())
