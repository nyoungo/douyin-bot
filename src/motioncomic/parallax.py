"""Depth-based 2.5D parallax renderer (multiplane, no local model).

Takes one still illustration + a grayscale depth map (bright = near) and renders
a vertical-screen depth-parallax clip:
  1. the raw depth map is refined with a grayscale guided filter so depth edges
     snap to the real RGB silhouette (removes the soft halo Depth-Anything leaves
     around foreground subjects);
  2. the image is split into K hard depth layers (an opaque inpainted far plate
     plus K-1 feathered bands). Hidden regions of each layer are inpainted
     (local colour extension near the band + smooth coarse fill far behind);
  3. every frame warps each layer with its own camera (near layers zoom / dolly /
     pan more than far layers, plus a gentle per-depth sinus drift), composites
     far -> near and pipes raw RGB frames to ffmpeg for grade / vignette / grain
     / x264 encoding.

CLI preview:
  python src/motioncomic/parallax.py --image img/s07.png --depth depth/s07.png \
      --out build/test_parallax.mp4 --duration 3 --motion pan_right \
      [--focus 0.5,0.5] [--thresholds 0.22,0.50] [--preview] [--scale 0.5]
"""
import argparse, math, os, subprocess, sys, time
from pathlib import Path

import numpy as np
from PIL import Image

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")

# camera presets: pan/tilt are camera-window positions in [0,1] (0.5 = centred); zoom range; dolly strength
MOTION_PRESETS = {
    "zoom_in":   {"zoom": [1.14, 1.27], "dolly": 0.18, "pan": [0.5, 0.5],   "tilt": [0.5, 0.5]},
    "zoom_out":  {"zoom": [1.27, 1.14], "dolly": 0.18, "pan": [0.5, 0.5],   "tilt": [0.5, 0.5]},
    "push_in":   {"zoom": [1.13, 1.32], "dolly": 0.24, "pan": [0.5, 0.5],   "tilt": [0.5, 0.5]},
    "pull_out":  {"zoom": [1.32, 1.13], "dolly": 0.24, "pan": [0.5, 0.5],   "tilt": [0.5, 0.5]},
    "pan_right": {"zoom": [1.20, 1.22], "dolly": 0.16, "pan": [0.42, 0.58], "tilt": [0.5, 0.5]},
    "pan_left":  {"zoom": [1.20, 1.22], "dolly": 0.16, "pan": [0.58, 0.42], "tilt": [0.5, 0.5]},
    "tilt_up":   {"zoom": [1.18, 1.22], "dolly": 0.16, "pan": [0.5, 0.5],   "tilt": [0.58, 0.42]},
    "tilt_down": {"zoom": [1.18, 1.22], "dolly": 0.16, "pan": [0.5, 0.5],   "tilt": [0.42, 0.58]},
    "diag_up":   {"zoom": [1.19, 1.26], "dolly": 0.18, "pan": [0.57, 0.43], "tilt": [0.56, 0.44]},
    "diag_down": {"zoom": [1.22, 1.18], "dolly": 0.18, "pan": [0.43, 0.57], "tilt": [0.44, 0.56]},
    "hold":      {"zoom": [1.17, 1.17], "dolly": 0.16, "pan": [0.5, 0.5],   "tilt": [0.5, 0.5]},
}
DEFAULT_DRIFT = [0.016, 0.011]
DEFAULT_THRESHOLDS = [0.22, 0.50]

GRADES = {
    "warm":  "eq=contrast=1.05:saturation=1.08,colorbalance=rs=0.03:gs=0.01:bs=-0.04:rh=0.02:bh=-0.03",
    "cool":  "eq=contrast=1.07:saturation=0.98:brightness=-0.01,colorbalance=rs=-0.02:bs=0.05:rm=-0.01:bh=0.03:rh=-0.02",
    "dusk":  "eq=contrast=1.06:saturation=1.03:brightness=-0.015,colorbalance=rs=0.03:bs=-0.04:rh=0.02:bh=-0.02",
    "night": "eq=contrast=1.08:saturation=0.92:brightness=-0.03,colorbalance=bs=0.06:bm=0.03:rh=-0.02",
}


def _smooth(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def _box_blur(a, r, passes=2):
    """Float32 edge-replicated box blur (cumsum), approximates Gaussian. a: HxW or HxWxC."""
    if r <= 0:
        return a
    squeeze = a.ndim == 2
    if squeeze:
        a = a[..., None]
    k = 2 * r + 1
    for _ in range(passes):
        pad = np.pad(a, ((r + 1, r), (0, 0), (0, 0)), mode="edge")
        cs = np.cumsum(pad, axis=0, dtype=np.float32)
        a = (cs[k:] - cs[:-k]) / k
        pad = np.pad(a, ((0, 0), (r + 1, r), (0, 0)), mode="edge")
        cs = np.cumsum(pad, axis=1, dtype=np.float32)
        a = (cs[:, k:] - cs[:, :-k]) / k
    return a[..., 0] if squeeze else a


def _resize_f(arr, size, resample=Image.Resampling.BICUBIC):
    """Resize float32 HxW or HxWxC to (w,h) via Pillow F mode per channel."""
    if arr.ndim == 2:
        return np.asarray(Image.fromarray(arr.astype(np.float32)).resize(size, resample), dtype=np.float32)
    return np.stack([_resize_f(arr[..., c], size, resample) for c in range(arr.shape[2])], axis=-1)


def load_depth(depth_path, size, smooth=2.0):
    """Load grayscale depth map, stretch to 0..1 (1%..99% percentiles), light smoothing."""
    d = Image.open(depth_path).convert("L").resize(size, Image.Resampling.LANCZOS)
    d = np.asarray(d, dtype=np.float32) / 255.0
    lo, hi = np.percentile(d, [1.0, 99.0])
    if hi - lo < 1e-4:
        hi = lo + 1e-4
    d = np.clip((d - lo) / (hi - lo), 0.0, 1.0)
    d = _box_blur(d, max(1, int(round(smooth))), passes=2)
    return d


def guided_depth(rgb_u8, d, r=6, eps=1e-3):
    """Grayscale-guided filter (He et al.) refining depth d (0..1) with the RGB image."""
    I = (rgb_u8.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)) / 255.0
    mean_I = _box_blur(I, r, passes=1)
    mean_p = _box_blur(d, r, passes=1)
    mean_Ip = _box_blur(I * d, r, passes=1)
    cov_Ip = mean_Ip - mean_I * mean_p
    mean_II = _box_blur(I * I, r, passes=1)
    var_I = mean_II - mean_I * mean_I
    a = cov_Ip / (var_I + eps)
    b = mean_p - a * mean_I
    mean_a = _box_blur(a, r, passes=1)
    mean_b = _box_blur(b, r, passes=1)
    return mean_a * I + mean_b


def _coarse_fill(rgb, M, factor=12):
    """Low-res normalized-convolution fill of unknown pixels (M=0); smooth, no ring banding."""
    H, W = M.shape
    cw, ch = max(12, W // factor), max(12, H // factor)
    rgb_c = _resize_f(rgb, (cw, ch), Image.Resampling.BOX)
    M_c = _resize_f(M, (cw, ch), Image.Resampling.BOX)
    src_c = rgb_c * M_c[..., None]
    filled = M_c.copy()
    out = src_c.copy()
    gmean = src_c.reshape(-1, 3).sum(axis=0) / max(float(M_c.sum()), 1e-6)
    for r in (1, 2, 4, 8, 16, 32):
        num = _box_blur(src_c, r, passes=2)
        den = _box_blur(M_c, r, passes=2)
        conf = np.clip(den / 0.06, 0.0, 1.0)
        alpha = conf * (1.0 - filled)
        if float(alpha.max()) > 1e-4:
            out += (num / np.maximum(den, 1e-6)[..., None]) * alpha[..., None]
            filled = filled + alpha
    rem = np.clip(1.0 - filled, 0.0, 1.0)
    if float(rem.max()) > 1e-4:
        out += gmean[None, None, :] * rem[..., None]
    return _resize_f(out, (W, H), Image.Resampling.BICUBIC)


def _fill_hidden(rgb, M):
    """Inpaint non-layer pixels (M=0): local blur extension near the band + coarse fill far behind."""
    if float(M.min()) > 0.999:
        return rgb.copy()
    coarse = _coarse_fill(rgb, M)
    src = rgb * M[..., None]
    out = src.copy()
    filled = M.copy()
    for r in (4, 10, 22):
        num = _box_blur(src, r, passes=2)
        den = _box_blur(M, r, passes=2)
        w_local = np.clip(den / 0.30, 0.0, 1.0)          # trust local colours only close to the band
        cand = (num / np.maximum(den, 1e-6)[..., None]) * w_local[..., None] + coarse * (1.0 - w_local[..., None])
        alpha = np.clip(den / 0.08, 0.0, 1.0) * (1.0 - filled)
        if float(alpha.max()) > 1e-4:
            out += cand * alpha[..., None]
            filled = filled + alpha
    rem = np.clip(1.0 - filled, 0.0, 1.0)
    if float(rem.max()) > 1e-4:
        out += coarse * rem[..., None]
    return out


def _parse_thresholds(desc):
    """Accept [0.22, 0.5], '0.22,0.5' or 'auto'."""
    if desc is None:
        return list(DEFAULT_THRESHOLDS)
    if isinstance(desc, str):
        if desc.lower() == "auto":
            return list(DEFAULT_THRESHOLDS)
        desc = [float(x) for x in desc.split(",") if x.strip()]
    out = sorted(float(x) for x in desc)
    return out or list(DEFAULT_THRESHOLDS)


def build_layers(img_path, depth_path, W, H, thresholds=None, gf_r=6, gf_eps=1e-3, smooth=2.0,
                 verbose=True):
    """Split the image into K layers (far -> near) with hidden regions inpainted.

    Layer 0 is an opaque inpainted background plate (alpha 255 everywhere), so any
    disocclusion behind a moving nearer layer reveals plausible background instead
    of a hole. Layers 1..K-1 are hard depth bands with a 1px feathered alpha.
    Returns a list of dicts: {"rgba": PIL RGBA, "depth": mean depth, "share": motion share, "frac": area}.
    """
    t0 = time.time()
    th = _parse_thresholds(thresholds)
    rgb_im = Image.open(img_path).convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    rgb_u8 = np.asarray(rgb_im)
    d = load_depth(depth_path, (W, H), smooth=smooth)
    q = np.clip(guided_depth(rgb_u8, d, r=gf_r, eps=gf_eps), 0.0, 1.0)
    labels = np.zeros((H, W), np.int32)
    for t in th:
        labels += (q > t)
    K = len(th) + 1
    rgb_f = rgb_u8.astype(np.float32)
    layers = []
    for k in range(K):
        M = (labels == k).astype(np.float32)
        cnt = float(M.sum())
        dmean = float((q * M).sum() / max(cnt, 1.0))
        if cnt < 20:
            continue
        if k == 0:
            a = np.ones((H, W), np.float32)
        else:
            a = _box_blur(M, 1, passes=1)
            a = np.clip((a - 0.15) / 0.7, 0.0, 1.0)
        out = np.clip(_fill_hidden(rgb_f, M), 0, 255).astype(np.uint8)
        rgba = Image.fromarray(np.dstack([out, (a * 255.0 + 0.5).astype(np.uint8)]))
        layers.append({"rgba": rgba, "depth": dmean, "share": 0.28 + 0.72 * dmean, "frac": cnt / float(W * H)})
    if not layers:  # degenerate depth: single opaque layer
        layers = [{"rgba": Image.fromarray(np.dstack([rgb_u8, np.full((H, W), 255, np.uint8)])),
                   "depth": 0.5, "share": 0.64, "frac": 1.0}]
    if verbose:
        desc = ", ".join(f"{L['depth']:.2f}({L['frac'] * 100:.0f}%)" for L in layers)
        print(f"[parallax] layers={len(layers)} th={th} depths=[{desc}] in {time.time() - t0:.1f}s", flush=True)
    return layers


def _motion_params(scene, story):
    """Resolve camera parameters from scene + story defaults."""
    p = dict(MOTION_PRESETS[scene.get("motion", "zoom_in")])
    p["drift"] = list(DEFAULT_DRIFT)
    p["ease"] = "inout"
    sp = story.get("parallax") or {}
    for key in ("drift", "ease"):
        if key in sp:
            p[key] = sp[key]
    if isinstance(sp.get("dolly"), (int, float)):
        p["dolly"] = float(sp["dolly"])
    op = scene.get("parallax") or {}
    for key in ("zoom", "dolly", "pan", "tilt", "drift", "ease"):
        if key in op:
            p[key] = op[key]
    return p


def render_frame(layers, u, params, focus, W, H):
    """Composite one parallax frame at normalized time u in [0,1]. Returns PIL RGB image."""
    SS, HS = layers[0]["rgba"].size
    ease = params.get("ease", "inout")
    e = u if ease == "linear" else _smooth(u)
    zoom = params["zoom"]
    z = zoom[0] + (zoom[1] - zoom[0]) * e
    camx = params["pan"][0] + (params["pan"][1] - params["pan"][0]) * e
    camy = params["tilt"][0] + (params["tilt"][1] - params["tilt"][0]) * e
    dx, dy = params["drift"]
    fx, fy = focus
    dolly = params["dolly"]
    two_pi_u = 2.0 * math.pi * u
    base = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    for L in layers:
        d = L["depth"]; sh = L["share"]
        zk = max(1.07, z * (1.0 + dolly * (d - 0.5)))
        gx = camx * sh + dx * math.sin(two_pi_u + d * 0.9) * sh + fx
        gy = camy * sh + dy * math.sin(two_pi_u + 1.3 + d * 0.7) * sh + fy
        gx = min(max(gx, 0.0), 1.0); gy = min(max(gy, 0.0), 1.0)
        wx = gx * (SS - SS / zk); wy = gy * (HS - HS / zk)
        coeffs = ((SS / zk) / W, 0.0, wx, 0.0, (HS / zk) / H, wy)
        warped = L["rgba"].transform((W, H), Image.Transform.AFFINE, coeffs, resample=Image.Resampling.BICUBIC)
        base.alpha_composite(warped)
    return base.convert("RGB")


def render_clip(img_path, depth_path, out_file, dur, W, H, fps=30, scene=None, story=None,
                preview_only=False, verbose=True):
    """Render a parallax shot clip (mp4), or with preview_only=True return 3 preview frames."""
    scene = scene or {}
    story = story or {}
    params = _motion_params(scene, story)
    focus = scene.get("focus") or [0.5, 0.5]
    op = scene.get("parallax") or {}
    t0 = time.time()
    layers = build_layers(img_path, depth_path, W, H, thresholds=op.get("thresholds"),
                          gf_r=int(op.get("gf_r", 6)), gf_eps=float(op.get("gf_eps", 1e-3)), verbose=verbose)
    D = max(2, int(round(dur * fps)))
    if preview_only:
        frames = [render_frame(layers, i / (D - 1), params, focus, W, H) for i in (0, D // 2, D - 1)]
        return {"frames": frames, "params": params}

    g = GRADES.get(scene.get("grade", ""), "")
    vf = (g + "," if g else "") + "vignette=PI/4.8,noise=alls=5:allf=t+u,format=yuv420p,setsar=1"
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
           "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
           "-an", str(out_file)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        denom = max(D - 1, 1)
        for i in range(D):
            fr = render_frame(layers, i / denom, params, focus, W, H)
            p.stdin.write(fr.tobytes())
        p.stdin.close()
        err = p.stderr.read().decode("utf-8", "replace")
        rc = p.wait()
        if rc != 0:
            raise RuntimeError(f"ffmpeg parallax encode failed ({rc}): {err[-800:]}")
    finally:
        try:
            p.kill()
        except Exception:
            pass
    if verbose:
        print(f"[parallax] rendered {D} frames ({D / fps:.2f}s) in {time.time() - t0:.1f}s total", flush=True)
    return D


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--depth", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--duration", type=float, default=3.0)
    ap.add_argument("--width", type=int, default=1080)
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--motion", default="pan_right")
    ap.add_argument("--focus", default="0.5,0.5")
    ap.add_argument("--thresholds", default="")
    ap.add_argument("--grade", default="")
    ap.add_argument("--preview", action="store_true", help="write 3 preview jpg frames instead of a clip")
    ap.add_argument("--scale", type=float, default=1.0, help="resolution scale for quick tests")
    a = ap.parse_args()
    fx, fy = [float(x) for x in a.focus.split(",")]
    scene = {"motion": a.motion, "focus": [fx, fy], "grade": a.grade}
    if a.thresholds:
        scene["parallax"] = {"thresholds": a.thresholds}
    W = int(round(a.width * a.scale)); H = int(round(a.height * a.scale))
    out = Path(a.out)
    if a.preview:
        r = render_clip(a.image, a.depth, out, a.duration, W, H, a.fps, scene, {}, preview_only=True)
        for j, fr in enumerate(r["frames"]):
            p = out.with_name(out.stem + f"_f{j}.jpg")
            fr.save(p, quality=90)
            print("saved", p)
    else:
        render_clip(a.image, a.depth, out, a.duration, W, H, a.fps, scene, {})


if __name__ == "__main__":
    main()
