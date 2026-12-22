"""Generate scene illustrations from story.json via the Agnes image API.

Usage: python src/motioncomic/gen_images.py demo/kongyiji/story.json [--force] [--only s01,s02]
All HTTP goes through agnes.ps1 (PowerShell/.NET) because this host's node/python TLS is filtered.
"""
import json, subprocess, sys, io, os, time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = Path(__file__).resolve().parent
PS1 = HERE / "agnes.ps1"
API_URL = "https://apihub.agnes-ai.com/v1/images/generations"

def run_ps(args, timeout=420):
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1)] + args
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, (p.stdout or "").strip() + " " + (p.stderr or "").strip()

def gen_one(scene, story, out_dir, build_dir, force=False):
    sid = scene["id"]
    out_img = out_dir / Path(scene["image"]).name  # image path in story.json is authoritative
    if out_img.exists() and not force:
        return sid, "skip (exists)"
    prompt = (scene.get("prompt") or "").strip()
    if not prompt:
        return sid, "skip (no prompt)"
    full = prompt + " " + story.get("style_suffix", "")
    raw = build_dir / f"raw_{sid}.json"
    resp = build_dir / f"resp_{sid}.json"
    raw.write_text(json.dumps({
        "model": story.get("image_model", "agnes-image-2.5-flash"),
        "prompt": full,
        "size": story.get("image_size", "1024x1792"),
        "n": 1,
    }, ensure_ascii=False), encoding="utf-8")
    rc, msg = run_ps(["-Url", API_URL, "-RawBody", str(raw), "-OutFile", str(resp), "-TimeoutSec", "300"])
    if rc != 0 or not resp.exists():
        return sid, f"FAIL api: {msg[:160]}"
    try:
        j = json.loads(resp.read_text(encoding="utf-8"))
        url = j["data"][0]["url"]
    except Exception as e:
        return sid, f"FAIL parse: {e} {resp.read_text(encoding='utf-8')[:160]}"
    # download (PowerShell / .NET)
    dl = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
          f"$ProgressPreference='SilentlyContinue'; Invoke-WebRequest -Uri '{url}' -OutFile '{out_img}' -TimeoutSec 120 -UseBasicParsing"]
    p = subprocess.run(dl, capture_output=True, text=True, timeout=180)
    if p.returncode != 0 or not out_img.exists() or out_img.stat().st_size < 10_000:
        return sid, f"FAIL download: {(p.stderr or p.stdout or '')[:160]}"
    return sid, f"ok {out_img.stat().st_size // 1024}KB"

def main():
    args = sys.argv[1:]
    story_path = Path(args[0]).resolve()
    force = "--force" in args
    only = None
    if "--only" in args:
        only = set(args[args.index("--only") + 1].split(","))
    story = json.loads(story_path.read_text(encoding="utf-8"))
    base = story_path.parent
    out_dir = base / "img"; out_dir.mkdir(parents=True, exist_ok=True)
    build_dir = base / "build"; build_dir.mkdir(parents=True, exist_ok=True)
    todo = [s for s in story["scenes"] if (s.get("prompt") or "").strip() and (only is None or s["id"] in only)]
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(gen_one, s, story, out_dir, build_dir, force): s["id"] for s in todo}
        for f in as_completed(futs):
            sid, msg = f.result()
            print(f"[{sid}] {msg}", flush=True)
    print(f"done in {time.time()-t0:.1f}s")

if __name__ == "__main__":
    main()
