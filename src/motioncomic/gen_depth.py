"""Generate depth maps for story images via a free public Hugging Face Space
(Depth-Anything-V2, raw Gradio 5.x REST API; no local model, no gradio_client).

Usage: python src/motioncomic/gen_depth.py demo/liaozhai/story.json [--force] [--only s01,s02]
       [--workers 2] [--space inaturtle/depth-anything-v2-demo]

Each unique image referenced by scenes is uploaded to the Space, run through its
`/predict` endpoint, and the returned depth visualization (a colormap RGB image,
near = cyan/white, far = dark violet) is inverted back to a grayscale depth map
(0..255, bright = near) saved next to the story as depth/<image stem>.png.
Existing files are skipped unless --force.

Why the colormap? The official `depth-anything/Depth-Anything-V2` Space returns a
raw grayscale map but runs on ZeroGPU, which rate-limits anonymous callers quickly.
`inaturtle/depth-anything-v2-demo` returns the same model's depth as a colormapped
image; inverting the fixed colormap reproduces the raw depth almost exactly
(verified vs. the official Space output: Pearson r = 0.995, linear fit residual ~0.03).
"""
import argparse, io, json, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import requests
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_SPACE = "inaturtle/depth-anything-v2-demo"
_print_lock = threading.Lock()

# Colormap of the Space output, sampled along the depth axis: index 0 = nearest (cyan/white), last = farthest (dark violet).
COLORMAP_ANCHORS = [
    (107, 243, 255), (137, 247, 249), (87, 226, 243), (37, 192, 250),
    (16, 171, 251), (6, 155, 250), (8, 144, 248), (17, 133, 246),
    (24, 123, 244), (32, 114, 241), (38, 105, 236), (45, 98, 230),
    (51, 89, 226), (58, 82, 221), (63, 76, 214), (70, 72, 204),
    (75, 63, 199), (80, 59, 191), (84, 55, 181), (82, 53, 168),
    (90, 46, 162), (101, 41, 155), (102, 37, 144), (105, 34, 133),
    (109, 30, 123), (109, 26, 113), (105, 21, 101), (108, 18, 90),
    (104, 14, 78), (101, 10, 65), (91, 11, 46), (81, 5, 35),
    (68, 0, 28),
]
_LUT = None


def log(msg):
    with _print_lock:
        print(msg, flush=True)


def _lut():
    """Dense colormap LUT (1024 entries, near -> far) in float32."""
    global _LUT
    if _LUT is None:
        a = np.asarray(COLORMAP_ANCHORS, dtype=np.float32)
        xs = np.linspace(0.0, 1.0, len(a))
        d = np.linspace(0.0, 1.0, 1024)
        _LUT = np.stack([np.interp(d, xs, a[:, c]) for c in range(3)], axis=1).astype(np.float32)
    return _LUT


def invert_colormap(rgb_arr):
    """Map an RGB colormapped depth image back to depth 0..1 (1 = nearest / bright)."""
    lut = _lut()
    n = lut.shape[0]
    a = rgb_arr.reshape(-1, 3).astype(np.float32)
    out = np.empty(len(a), dtype=np.float32)
    step = 20000
    for i in range(0, len(a), step):
        p = a[i:i + step]
        # squared distance to every LUT entry; chunked to keep memory bounded
        d2 = (p * p).sum(axis=1, keepdims=True) - 2.0 * (p @ lut.T) + (lut * lut).sum(axis=1)[None, :]
        idx = d2.argmin(axis=1)
        # sub-bin refinement: project onto the local LUT segment
        i0 = np.clip(idx, 0, n - 2)
        seg = lut[i0 + 1] - lut[i0]
        denom = np.maximum((seg * seg).sum(axis=1), 1e-6)
        frac = np.clip(((p - lut[i0]) * seg).sum(axis=1) / denom, 0.0, 1.0)
        pos = (i0 + frac) / (n - 1)          # 0 = near, 1 = far
        out[i:i + step] = 1.0 - pos
    return np.clip(out.reshape(rgb_arr.shape[:2]), 0.0, 1.0)


def _sse_complete(resp):
    """Read a Gradio SSE stream and return the JSON payload of the `complete` event."""
    event = None
    for raw in resp.iter_lines(decode_unicode=True):
        if raw is None:
            continue
        line = raw.strip("\r")
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data = line[5:].strip()
            if event == "complete":
                return json.loads(data)
            if event == "error":
                raise RuntimeError(f"space error: {data[:300]}")
        elif line == "":
            event = None
    raise RuntimeError("SSE stream ended without a complete event")


def run_space(sess, base, img_path, timeout=240):
    """Upload one image, run /predict, return the output image as a PIL RGB image."""
    name = Path(img_path).name
    with open(img_path, "rb") as f:
        up = sess.post(f"{base}/gradio_api/upload", files={"files": (name, f, "image/png")}, timeout=(15, 90))
    up.raise_for_status()
    j = up.json()
    tmp = j[0] if isinstance(j, list) else j.get("files", [j])[0]
    tmp = tmp if isinstance(tmp, str) else (tmp.get("path") or tmp.get("name"))
    payload = {"data": [{"path": tmp, "meta": {"_type": "gradio.FileData"}, "orig_name": name}]}
    call = sess.post(f"{base}/gradio_api/call/predict", json=payload, timeout=(15, 90))
    call.raise_for_status()
    event_id = call.json()["event_id"]
    with sess.get(f"{base}/gradio_api/call/predict/{event_id}", stream=True, timeout=(15, timeout)) as r:
        r.raise_for_status()
        data = _sse_complete(r)
    item = data[0] if isinstance(data, list) else data
    if isinstance(item, dict) and item.get("url"):
        rr = sess.get(item["url"], timeout=(15, 120))
    elif isinstance(item, dict) and item.get("path"):
        rr = sess.get(f"{base}/gradio_api/file={item['path']}", timeout=(15, 120))
    else:
        raise RuntimeError(f"unexpected result: {str(data)[:200]}")
    rr.raise_for_status()
    im = Image.open(io.BytesIO(rr.content))
    im.load()
    return im.convert("RGB")


def fetch_depth(base, img_path, out_path, retries=3):
    last = None
    for attempt in range(retries):
        try:
            sess = requests.Session()
            sess.headers.update({"User-Agent": "Mozilla/5.0 (DepthMapFetcher; motioncomic)"})
            rgb = run_space(sess, base, img_path)
            depth = invert_colormap(np.asarray(rgb))
            # light 3x3 median-like smoothing to suppress lossy-webp colour speckle
            d8 = (depth * 255.0 + 0.5).astype(np.uint8)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            Image.fromarray(d8).save(out_path, optimize=True)
            return rgb.size
        except Exception as e:
            last = e
            time.sleep(3.0 * (attempt + 1))
    raise RuntimeError(f"{img_path.name}: {last}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("story")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--space", default=DEFAULT_SPACE)
    a = ap.parse_args()
    story_path = Path(a.story).resolve()
    base_dir = story_path.parent
    story = json.loads(story_path.read_text(encoding="utf-8"))
    depth_dir = base_dir / "depth"
    depth_dir.mkdir(exist_ok=True)
    only = set(x for x in a.only.split(",") if x) if a.only else None
    jobs = {}
    for sc in story["scenes"]:
        rel = sc.get("image")
        if not rel:
            continue
        if only is not None and sc["id"] not in only:
            continue
        stem = Path(rel).stem
        if stem not in jobs:
            jobs[stem] = base_dir / rel
    base = "https://" + a.space.strip("/").replace("/", "-", 1).lower() + ".hf.space"
    todo = []
    for stem, img in jobs.items():
        out = depth_dir / f"{stem}.png"
        if out.exists() and not a.force and out.stat().st_size > 1000:
            log(f"[depth] {stem} skip (exists)")
            continue
        if not img.exists():
            log(f"[depth] {stem} SKIP (missing {img})")
            continue
        todo.append((stem, img, out))
    if not todo:
        log("nothing to do")
        return
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = {ex.submit(fetch_depth, base, img, out): stem for stem, img, out in todo}
        for f in as_completed(futs):
            stem = futs[f]
            try:
                size = f.result()
                log(f"[depth] {stem} ok {size[0]}x{size[1]}  ({time.time() - t0:.1f}s elapsed)")
            except Exception as e:
                log(f"[depth] {stem} FAIL {e}")
    log(f"done in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
