"""2.5D motion-comic builder: story.json -> TTS -> subtitles -> parallax shots -> xfade -> mux.

Usage: python src/motioncomic/build.py demo/kongyiji/story.json [--no-bgm] [--skip-tts]

Pipeline (all local, free):
  edge-tts (per scene narration + word boundaries)  ->  ASS subtitles
  depth parallax (stills + depth maps, 2.5D camera)  ->  ffmpeg zoompan fallback when no depth map
  xfade + grade + grain + subtitles                  ->  synthesized pentatonic pluck BGM -> loudnorm mix -> mp4

Env: REBUILD_SHOTS=1 / REBUILD_XFADE=1 force re-render; SHOT_WORKERS=N sets parallel shot workers.
"""
import asyncio, json, os, re, subprocess, sys, time, wave, math, random, struct
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")

# ---------------------------------------------------------------- helpers
def run(cmd, cwd=None, timeout=1200):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if p.returncode != 0:
        tail = "\n".join((p.stderr or "").splitlines()[-12:])
        raise RuntimeError(f"cmd failed ({p.returncode}): {' '.join(map(str, cmd[:6]))} ...\n{tail}")
    return p.stdout

def ffprobe_duration(path):
    out = run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(out.strip())

def ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"

# ---------------------------------------------------------------- TTS
async def tts_scene(scene, voice, rate, pitch, mp3_path):
    import edge_tts
    for attempt in range(3):
        try:
            com = edge_tts.Communicate(scene["narration"], voice, rate=rate, pitch=pitch, boundary="WordBoundary")
            audio = bytearray(); marks = []
            async for ch in com.stream():
                if ch["type"] == "audio":
                    audio.extend(ch["data"])
                elif ch["type"] == "WordBoundary":
                    marks.append({"t": ch["offset"] / 1e7, "d": ch["duration"] / 1e7, "text": ch["text"]})
            if len(audio) < 1000:
                raise RuntimeError("empty audio")
            mp3_path.write_bytes(bytes(audio))
            return marks
        except Exception as e:
            if attempt == 2:
                raise
            await asyncio.sleep(1.5 * (attempt + 1))

# ---------------------------------------------------------------- subtitles
STRONG = "。！？；：.!?;:"
SOFT = "，、,…—,"
def chunk_marks(marks, maxlen=13):
    """Split narration into balanced subtitle lines at word boundaries.
    Sentences end on strong punctuation; long sentences are split evenly, preferring soft punctuation."""
    tokens = [(m["text"].strip(), m["t"], m["t"] + m["d"]) for m in marks if (m.get("text") or "").strip()]
    sentences = []; cur = []
    for tk in tokens:
        cur.append(tk)
        if tk[0][-1] in STRONG:
            sentences.append(cur); cur = []
    if cur:
        sentences.append(cur)
    pieces = []
    for sent in sentences:
        rest = sent[:]
        while sum(len(t[0]) for t in rest) > maxlen and len(rest) > 1:
            total = sum(len(t[0]) for t in rest)
            target = total / math.ceil(total / maxlen)
            best = None; acc = 0
            for i, t in enumerate(rest[:-1]):
                acc += len(t[0])
                score = abs(acc - target) - (1.2 if t[0][-1] in SOFT else 0.0)
                if best is None or score < best[0]:
                    best = (score, i)
            pieces.append(rest[:best[1] + 1]); rest = rest[best[1] + 1:]
        if rest:
            pieces.append(rest)
    out = []
    for part in pieces:
        txt = "".join(t[0] for t in part)
        out.append((txt, part[0][1], part[-1][2]))
    return out

def clean_sub(s):
    s = s.strip()
    s = re.sub(r"^[—\-…\s]+", "", s)
    s = re.sub(r"[，。；、,;：:]+$", "", s)
    s = s.replace("——", "，")
    return s.strip()

PUNCT_ALL = set("，。、；：！？…—“”‘’《》（）〈〉·「」『』,.;:!?\"'()[]{} \u3000")
VIS_STRONG = "。！？；："
VIS_SOFT = "，、,;"


def _vis_len(s):
    return sum(1 for c in s if c not in PUNCT_ALL)


def _char_times(text, marks, speech):
    """Per-character (start, end) seconds relative to line start, aligned to TTS word boundaries."""
    timed = []
    for m in (marks or []):
        t = (m.get("text") or "").strip()
        n = len(t)
        if not n:
            continue
        t0, d = float(m.get("t", 0.0)), float(m.get("d", 0.0))
        for i, ch in enumerate(t):
            timed.append((ch, t0 + d * i / n, t0 + d * (i + 1) / n))
    out = []
    k = 0
    ok = bool(timed)
    for ch in text:
        if ch in PUNCT_ALL:
            if out:
                out.append((ch, out[-1][2], out[-1][2]))
            else:
                out.append((ch, 0.0, 0.0))
            continue
        j = k
        while j < len(timed) and j < k + 2 and timed[j][0] != ch:
            j += 1
        if j < len(timed) and timed[j][0] == ch:
            out.append((ch, timed[j][1], timed[j][2]))
            k = j + 1
        else:
            ok = False
            break
    if not ok or len(out) != len(text):
        n = max(1, len(text))
        out = [(ch, speech * i / n, speech * (i + 1) / n) for i, ch in enumerate(text)]
    return out


def chunk_narration(text, marks, maxlen=12, speech=None):
    """Punctuation-aware subtitle lines, balanced per sentence, timed by TTS word boundaries.
    Returns [(raw_text, start_s, end_s)] with times relative to the narration line start."""
    text = (text or "").strip()
    if not text:
        return []
    if speech is None:
        speech = (marks[-1]["t"] + marks[-1]["d"]) if marks else len(text) * 0.22
    ct = _char_times(text, marks, speech)

    def split_keep(s, delims, base=0):
        parts = []
        cur = ""
        start = 0
        for i, ch in enumerate(s):
            cur += ch
            if ch in delims:
                parts.append((base + start, cur))
                cur = ""
                start = i + 1
        if cur:
            parts.append((base + start, cur))
        return parts

    lines = []  # (start_char_index, raw_text)
    for s_off, sent in split_keep(text, VIS_STRONG):
        clauses = split_keep(sent, VIS_SOFT, s_off)
        fixed = []
        for o, c in clauses:
            if _vis_len(c) <= maxlen:
                fixed.append((o, c))
                continue
            # overlong clause without punctuation: cut into balanced pieces
            k = math.ceil(_vis_len(c) / maxlen)
            per = math.ceil(_vis_len(c) / k)
            seg_start = 0
            cnt = 0
            segs = []
            for i, ch in enumerate(c):
                if ch not in PUNCT_ALL:
                    cnt += 1
                if cnt >= per and i < len(c) - 1:
                    segs.append((o + seg_start, c[seg_start:i + 1]))
                    seg_start = i + 1
                    cnt = 0
            segs.append((o + seg_start, c[seg_start:]))
            fixed += segs
        tot = sum(_vis_len(c) for _, c in fixed)
        target = tot / max(1, math.ceil(tot / maxlen))
        m = len(fixed)
        INF = float("inf")
        dp = [INF] * (m + 1)
        prev = [-1] * (m + 1)
        dp[0] = 0.0
        for i in range(m):
            if dp[i] == INF:
                continue
            ln = 0
            for j in range(i, m):
                ln += _vis_len(fixed[j][1])
                if ln > maxlen:
                    break
                cost = dp[i] + (ln - target) ** 2
                if cost < dp[j + 1]:
                    dp[j + 1] = cost
                    prev[j + 1] = i
        if dp[m] == INF:
            # cannot satisfy maxlen: fall back to one line per clause
            groups = [(i, i + 1) for i in range(m)]
        else:
            groups = []
            j = m
            while j > 0:
                i = prev[j]
                if i < 0:
                    i = j - 1
                groups.append((i, j))
                j = i
            groups.reverse()
        for i, j in groups:
            o = fixed[i][0]
            raw = "".join(c for _, c in fixed[i:j])
            lines.append((o, raw))
    out = []
    for li, (o, raw) in enumerate(lines):
        ms = ct[o][1]
        last_idx = max((i for i, ch in enumerate(raw) if ch not in PUNCT_ALL), default=len(raw) - 1)
        me = ct[min(len(ct) - 1, o + last_idx)][2]
        out.append((raw, ms, me))
    return out

def build_ass(story, timeline, out_path, W, H, n_lines):
    trans = story.get("transition", 0.6)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.601

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Narr,KaiTi,60,&H00FFFFFF,&H000000FF,&H001A1A1A,&H96000000,0,0,0,0,100,100,1,0,1,3.2,1.4,2,70,70,260,1
Style: Tag,KaiTi,34,&H00E8E8E8,&H000000FF,&H00101010,&H78000000,0,0,0,0,100,100,2,0,1,1.6,0.6,7,56,0,70,1
Style: Big,KaiTi,210,&H00F2F6F8,&H000000FF,&H001A1A1A,&H96000000,1,0,0,0,100,100,16,0,1,4,2.5,5,0,0,0,1
Style: Mid,KaiTi,70,&H00F2F6F8,&H000000FF,&H001A1A1A,&H96000000,0,0,0,0,100,100,8,0,1,2.6,1.4,5,0,0,0,1
Style: Small,KaiTi,42,&H00E8EEF2,&H000000FF,&H001A1A1A,&H96000000,0,0,0,0,100,100,4,0,1,2,1.0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    scenes = story["scenes"]
    t_map = {t["id"]: t for t in timeline}
    t_end_all = timeline[-1]["end"]

    def esc(s):
        return str(s).replace("\\", "＼").replace("{", "｛").replace("}", "｝")

    # ---- text content resolved from story.json (title/author/cards); kongyiji-compatible defaults
    title = story.get("title", "")
    author = story.get("author", "")
    tc = story.get("title_card") or {}
    title_big = tc.get("title") or title
    title_sub = tc.get("sub") or (" ".join(author) if author else "")
    title_note = tc.get("note") or story.get("source", "")
    end_lines = story.get("end_lines") or [
        f"原著 · {author}《{title}》",
        "本片画面由 AI 辅助生成",
        "2.5D 动态漫 · 公版文学",
    ]
    tag = story.get("tag") or f"{author}《{title}》"
    cx = W // 2
    # end card: fit the credit line inside a safe width (CJK glyph advance = fontsize + fsp)
    first_end = end_lines[0] if end_lines else ""
    if isinstance(first_end, dict):
        first_end = first_end.get("text", "")
    max_fs = 70
    fs0 = max(28, min(max_fs, int((W - 110) / max(1, len(str(first_end))) * 1.06)))
    end_layout = [(800, "Mid", 0, 0.35), (920, "Small", 3, 0.60), (990, "Small", 3, 0.60)]

    for sc in scenes:
        t = t_map[sc["id"]]
        S, E = t["start"], t["end"]
        if sc.get("type") == "title":
            ev.append(f"Dialogue: 1,{ass_time(S+0.15)},{ass_time(E-0.05)},Big,,0,0,0,,{{\\an5\\pos({cx},700)\\fsp18\\fad(650,450)}}{esc(title_big)}")
            if title_sub:
                ev.append(f"Dialogue: 1,{ass_time(S+0.45)},{ass_time(E-0.05)},Mid,,0,0,0,,{{\\an5\\pos({cx},930)\\fsp10\\fad(650,450)}}{esc(title_sub)}")
            if title_note:
                ev.append(f"Dialogue: 1,{ass_time(S+0.70)},{ass_time(E-0.05)},Small,,0,0,0,,{{\\an5\\pos({cx},1040)\\fsp4\\fad(650,450)}}{esc(title_note)}")
        elif sc.get("type") == "end":
            for k, line in enumerate(end_lines[:len(end_layout)]):
                y, style, fsp, dt = end_layout[k]
                # optional per-line font-size override: {"text": ..., "fs": 56}
                fs_ov = 0
                if isinstance(line, dict):
                    fs_ov = int(line.get("fs", 0)) or 0
                    line = line.get("text", "")
                if k == 0:
                    fs_ov = fs_ov or fs0
                fs_tag = f"\\fs{fs_ov}" if fs_ov else ""
                ev.append(f"Dialogue: 1,{ass_time(S+dt)},{ass_time(t_end_all-0.15)},{style},,0,0,0,,{{\\an5\\pos({cx},{y}){fs_tag}\\fsp{fsp}\\fad(700,500)}}{esc(line)}")
        else:
            # word-boundary timed narration subtitles
            marks = t.get("marks") or []
            line_end = t["line_start"] + t["speech"]
            chunks = chunk_narration(sc.get("narration", ""), marks, maxlen=13, speech=t["speech"]) or chunk_marks(marks)
            for i, (txt, ms, me) in enumerate(chunks):
                s = t["line_start"] + ms
                nxt = chunks[i + 1][1] if i + 1 < len(chunks) else None
                e = t["line_start"] + (nxt if nxt is not None else min(me + 0.45, t["speech"]))
                e = min(e, line_end + 0.35)
                disp = clean_sub(txt)
                if not disp:
                    continue
                ev.append(f"Dialogue: 2,{ass_time(s)},{ass_time(max(e, s + 0.2))},Narr,,0,0,0,,{{\\fad(90,90)}}{esc(disp)}")

    # persistent top-left tag over the narration part
    first_story = next((t for t in timeline if t.get("type") == "story"), None)
    last_story = next((t for t in reversed(timeline) if t.get("type") == "story"), None)
    if first_story and last_story and tag:
        ev.append(f"Dialogue: 0,{ass_time(first_story['start']+0.4)},{ass_time(last_story['end']-0.2)},Tag,,0,0,0,,{{\\alpha&H46&\\fad(400,400)}}{esc(tag)}")

    # sort by layer then start time
    def key(e):
        p = e[len("Dialogue: "):].split(",")
        return (int(p[0]), p[1])
    ev.sort(key=key)
    out_path.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
    return len(ev)

# ---------------------------------------------------------------- BGM
def make_bgm(dur, out_wav, sr=22050):
    random.seed(7)
    N = int(dur * sr) + 1
    L = [0.0] * N

    def pluck(freq, dur_s, amp):
        n = max(2, int(sr / freq)); m = int(dur_s * sr)
        ring = [random.uniform(-1, 1) * 0.5 for _ in range(n)]
        # soften initial noise (low-pass) for a warmer pluck
        for i in range(1, n):
            ring[i] = 0.5 * (ring[i] + ring[i - 1])
        d = 0.994 ** (1.0 / n)   # per-sample ring damping -> ~3-4s sustain
        out = [0.0] * m
        idx = 0; prev = 0.0
        for i in range(m):
            v = ring[idx]
            out[i] = v
            ring[idx] = (0.5 * (v + prev)) * d
            prev = v
            idx += 1
            if idx == n:
                idx = 0
        # envelope: quick attack, gentle fade at the tail
        a = int(0.004 * sr); f = int(0.35 * sr)
        for i in range(min(a, m)):
            out[i] *= i / a
        for i in range(min(f, m)):
            out[m - 1 - i] *= i / f
        return [x * amp for x in out]

    def add(buf, start_s, amp=1.0):
        off = int(start_s * sr)
        for i, v in enumerate(buf):
            if i + off >= N:
                break
            L[i + off] += v

    # D minor pentatonic: D F G A C
    D4, F4, G4, A4, C5, D5 = 293.66, 349.23, 392.00, 440.00, 523.25, 587.33
    D3, F3, A3 = 146.83, 174.61, 220.00
    melody = [D4, A4, C5, None, D5, C5, A4, G4, F4, None, G4, A4, None, C5, A4, G4,
              F4, D4, None, G4, A4, C5, D5, None, A4, G4, F4, D4, None, D4, A4, D4]
    beat = 1.55
    t = 0.9
    i = 0
    while t < dur - 2.5:
        nf = melody[i % len(melody)]
        if nf:
            add(pluck(nf, 3.2, 0.30 if nf >= 500 else 0.36), t + random.uniform(-0.01, 0.01))
        if i % 4 == 0:
            add(pluck(D3 if (i // 4) % 2 == 0 else A3, 4.0, 0.34), t)
        if i % 8 == 3:
            add(pluck(D4 if (i // 8) % 2 == 0 else F4, 2.8, 0.18), t + beat * 0.5)
        t += beat; i += 1

    # low drone (D2 + A2) with slow swell
    for i in range(N):
        tt = i / sr
        lfo = 0.6 + 0.4 * math.sin(2 * math.pi * tt / 11.0)
        L[i] += 0.045 * lfo * math.sin(2 * math.pi * 73.42 * tt)
        L[i] += 0.028 * lfo * math.sin(2 * math.pi * 110.0 * tt)

    # simple reverb (sparse delayed copies)
    def rev(x, delay_s, g):
        d = int(delay_s * sr)
        out = x[:]
        for i in range(d, N):
            out[i] += g * x[i - d]
        return out
    y = rev(L, 0.113, 0.26)
    y = rev(y, 0.179, 0.18)
    y = rev(y, 0.277, 0.11)

    # master: fade in/out, normalize to peak 0.55
    fi = int(1.2 * sr); fo = int(3.2 * sr)
    for i in range(fi):
        y[i] *= i / fi
    for i in range(fo):
        y[N - 1 - i] *= i / fo
    peak = max(1e-9, max(abs(v) for v in y))
    k = 0.55 / peak
    with wave.open(str(out_wav), "w") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, v * k)) * 32767)) for v in y))
    return out_wav

# ---------------------------------------------------------------- video
MOTIONS = {
    "zoom_in":   lambda f: (1.00, 1.13, f[0], f[0], f[1], f[1]),
    "zoom_out":  lambda f: (1.15, 1.00, f[0], f[0], f[1], f[1]),
    "pan_right": lambda f: (1.12, 1.12, 0.10, 0.90, f[1], f[1]),
    "pan_left":  lambda f: (1.12, 1.12, 0.90, 0.10, f[1], f[1]),
    "tilt_down": lambda f: (1.10, 1.10, f[0], f[0], 0.08, 0.92),
    "tilt_up":   lambda f: (1.10, 1.10, f[0], f[0], 0.92, 0.08),
    "diag_up":   lambda f: (1.22, 1.40, 0.50, 0.50, 0.80, 0.62),
    "diag_down": lambda f: (1.06, 1.18, 0.35, 0.65, 0.30, 0.65),
}
GRADES = {
    "warm":  "eq=contrast=1.05:saturation=1.08,colorbalance=rs=0.03:gs=0.01:bs=-0.04:rh=0.02:bh=-0.03",
    "cool":  "eq=contrast=1.07:saturation=0.98:brightness=-0.01,colorbalance=rs=-0.02:bs=0.05:rm=-0.01:bh=0.03:rh=-0.02",
    "dusk":  "eq=contrast=1.06:saturation=1.03:brightness=-0.015,colorbalance=rs=0.03:bs=-0.04:rh=0.02:bh=-0.02",
    "night": "eq=contrast=1.08:saturation=0.92:brightness=-0.03,colorbalance=bs=0.06:bm=0.03:rh=-0.02",
}

def render_shot(sc, dur, out_file, W, H, fps, cwd):
    D = max(2, int(round(dur * fps)))
    N = D - 1
    f = sc.get("focus") or [0.5, 0.5]
    z0, z1, px0, px1, py0, py1 = MOTIONS[sc.get("motion", "zoom_in")](f)
    zexpr = f"{z0:.4f}+({z1 - z0:.4f})*on/{N}"
    xexpr = f"(iw-iw/zoom)*({px0:.4f}+({px1 - px0:.4f})*on/{N})"
    yexpr = f"(ih-ih/zoom)*({py0:.4f}+({py1 - py0:.4f})*on/{N})"
    vf = (
        f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase:flags=lanczos,crop={W * 2}:{H * 2},"
        f"zoompan=z='{zexpr}':x='{xexpr}':y='{yexpr}':d={D}:s={W}x{H}:fps={fps},"
    )
    g = GRADES.get(sc.get("grade", ""), "")
    if g:
        vf += g + ","
    vf += f"vignette=PI/4.8,noise=alls=5:allf=t+u,format=yuv420p,setsar=1"
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", sc["image"], "-vf", vf,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-an", str(out_file)]
    run(cmd, cwd=cwd)
    return D / fps


def depth_path_for(scene, base, story):
    """Depth map for a scene (story['depth_map'] pattern, '{stem}' = image stem), or None."""
    if scene.get("no_parallax"):
        return None
    pat = scene.get("depth") or story.get("depth_map") or "depth/{stem}.png"
    stem = Path(scene["image"]).stem
    p = base / pat.format(stem=stem, id=scene["id"])
    return p if p.exists() else None


def render_shot_task(job):
    """Worker: render one shot clip. Uses depth parallax when a depth map exists, else ffmpeg zoompan.
    job = {i, sid, scene, story, base, out, dur, W, H, fps, depth}  (all picklable)."""
    scene, story, base, out = job["scene"], job["story"], job["base"], job["out"]
    t0 = time.time()
    if job.get("depth"):
        import parallax
        img_abs = str(Path(base) / scene["image"])
        parallax.render_clip(img_abs, job["depth"], str(out), job["dur"], job["W"], job["H"], job["fps"],
                             scene=scene, story=story, verbose=False)
        return job["i"], job["sid"], time.time() - t0, "parallax"
    render_shot(scene, job["dur"], str(out), job["W"], job["H"], job["fps"], base)
    return job["i"], job["sid"], time.time() - t0, "zoompan"


def render_shot_local(job, log=print):
    """In-process shot renderer with live progress (used when only one shot needs rendering)."""
    import parallax
    scene, story, base, out = job["scene"], job["story"], job["base"], job["out"]
    t0 = time.time()
    if job.get("depth"):
        img_abs = str(Path(base) / scene["image"])
        parallax.render_clip(img_abs, job["depth"], str(out), job["dur"], job["W"], job["H"], job["fps"],
                             scene=scene, story=story, verbose=True)
        log(f"[shot] {scene['id']} {job['dur']:.2f}s ({time.time() - t0:.1f}s, parallax)")
    else:
        render_shot(scene, job["dur"], out, job["W"], job["H"], job["fps"], base)
        log(f"[shot] {scene['id']} {job['dur']:.2f}s ({time.time() - t0:.1f}s, zoompan)")

# ---------------------------------------------------------------- main
def main():
    args = sys.argv[1:]
    if not args:
        print("usage: build.py <story.json>"); sys.exit(1)
    story_path = Path(args[0]).resolve()
    no_bgm = "--no-bgm" in args
    skip_tts = "--skip-tts" in args
    story = json.loads(story_path.read_text(encoding="utf-8"))
    base = story_path.parent
    build = base / "build"; build.mkdir(exist_ok=True)
    outd = base / "out"; outd.mkdir(exist_ok=True)
    W, H, fps = story.get("width", 1080), story.get("height", 1920), story.get("fps", 30)
    trans = story.get("transition", 0.6)
    pre, tail = story.get("lead_in", 0.35), story.get("tail", 0.70)
    scenes = story["scenes"]
    voice = story.get("voice", "zh-CN-YunyangNeural")
    rate = story.get("rate", "-8%")
    pitch = story.get("pitch", "-2Hz")

    # ---- 1) TTS
    async def do_tts():
        for sc in scenes:
            if not (sc.get("narration") or "").strip():
                continue
            mp3 = base / "audio" / f"{sc['id']}.mp3"
            meta = base / "audio" / f"{sc['id']}.json"
            if skip_tts and mp3.exists() and meta.exists():
                continue
            marks = await tts_scene(sc, voice, rate, pitch, mp3)
            meta.write_text(json.dumps(marks, ensure_ascii=False), encoding="utf-8")
            print(f"[tts] {sc['id']}  {ffprobe_duration(mp3):.2f}s  marks={len(marks)}", flush=True)
    (base / "audio").mkdir(exist_ok=True)
    asyncio.run(do_tts())

    # ---- 2) timeline
    timeline = []
    t = 0.0
    for i, sc in enumerate(scenes):
        if i == 0:
            start = 0.0
        else:
            start = timeline[-1]["start"] + timeline[-1]["dur"] - trans
        if (sc.get("narration") or "").strip():
            mp3 = base / "audio" / f"{sc['id']}.mp3"
            marks = json.loads((base / "audio" / f"{sc['id']}.json").read_text(encoding="utf-8"))
            speech = ffprobe_duration(mp3)
            dur = pre + speech + tail
            item = {"id": sc["id"], "type": "story", "start": start, "dur": dur, "end": start + dur,
                    "line_start": start + pre, "speech": speech, "mp3": str(mp3), "marks": marks}
        else:
            dur = float(sc.get("duration", 3.0))
            item = {"id": sc["id"], "type": sc.get("type", "card"), "start": start, "dur": dur, "end": start + dur}
        timeline.append(item)
    total = timeline[-1]["start"] + timeline[-1]["dur"]
    print("\n[timeline]")
    for it in timeline:
        extra = f" speech={it['speech']:.2f}s" if it["type"] == "story" else ""
        print(f"  {it['id']:<6} start={it['start']:6.2f}  dur={it['dur']:5.2f}  end={it['end']:6.2f}{extra}")
    print(f"  total = {total:.2f}s\n")

    # ---- 3) subtitles
    n_lines = build_ass(story, timeline, build / "subs.ass", W, H, len(timeline))
    print(f"[ass] {n_lines} events -> build/subs.ass")

    # ---- 4) shots (depth parallax when a depth map exists, else ffmpeg zoompan)
    shot_files = []
    jobs = []
    rebuild_shots = os.environ.get("REBUILD_SHOTS") == "1"
    for i, (sc, it) in enumerate(zip(scenes, timeline)):
        out = build / f"shot_{i:02d}_{sc['id']}.mp4"
        shot_files.append(out.relative_to(base).as_posix())
        if out.exists() and not rebuild_shots:
            continue
        dp = depth_path_for(sc, base, story)
        jobs.append({"i": i, "sid": sc["id"], "scene": sc, "story": story, "base": str(base),
                     "out": str(out), "dur": it["dur"], "W": W, "H": H, "fps": fps,
                     "depth": str(dp) if dp else None})
    if jobs:
        try:
            ncpu = os.cpu_count() or 4
        except Exception:
            ncpu = 4
        env_w = os.environ.get("SHOT_WORKERS", "").strip()
        workers = int(env_w) if env_w.isdigit() and int(env_w) > 0 else min(8, max(1, ncpu - 2))
        workers = max(1, min(workers, len(jobs)))
        n_par = sum(1 for j in jobs if j["depth"])
        print(f"[shots] rendering {len(jobs)} shot(s) ({n_par} parallax, {len(jobs) - n_par} zoompan) with {workers} worker(s) ...", flush=True)
        t_all = time.time()
        if workers == 1:
            for job in jobs:
                render_shot_local(job)
        else:
            import multiprocessing as mp
            with mp.Pool(workers) as pool:
                for i, sid, secs, kind in pool.imap_unordered(render_shot_task, jobs):
                    print(f"[shot] {sid} done ({secs:.1f}s, {kind})", flush=True)
        print(f"[shots] all done in {time.time() - t_all:.1f}s", flush=True)

    # ---- 5) xfade chain + subtitles
    n = len(scenes)
    inputs = []
    for f in shot_files:
        inputs += ["-i", f]
    fc = []
    prev = "[0:v]"
    for i in range(1, n):
        offset = timeline[i]["start"]
        outl = f"[v{i}]" if i < n - 1 else "[vx]"
        fc.append(f"{prev}[{i}:v]xfade=transition=fade:duration={trans}:offset={offset:.3f}{outl}")
        prev = outl
    fc.append(f"[vx]fade=t=in:st=0:d=0.5,fade=t=out:st={total - 1.0:.3f}:d=1.0,ass=build/subs.ass,format=yuv420p[vout]")
    video_only = build / "video.mp4"
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"] + inputs + [
        "-filter_complex", ";".join(fc), "-map", "[vout]", "-c:v", "libx264", "-preset", "medium", "-crf", "21",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-an", "build/video.mp4"]
    if not video_only.exists() or os.environ.get("REBUILD_XFADE") == "1":
        print("[xfade] rendering final video ...", flush=True)
        t0 = time.time()
        run(cmd, cwd=base)
        print(f"[xfade] done {time.time() - t0:.1f}s")
    else:
        print("[xfade] skip (build/video.mp4 exists)")

    # ---- 6) audio mix
    mix_inputs = []; af = []; labels = []
    for i, it in enumerate(timeline):
        if it["type"] != "story":
            continue
        delay_ms = int(round(it["line_start"] * 1000))
        mix_inputs += ["-i", os.path.relpath(it["mp3"], base)]
        k = len(labels)
        af.append(f"[{k}:a]aresample=44100,adelay={delay_ms}|{delay_ms},volume=1.0[a{k}]")
        labels.append(f"[a{k}]")
    nv = len(labels)
    if not no_bgm:
        bgm = build / "bgm.wav"
        t0 = time.time()
        make_bgm(total + 0.2, bgm)
        print(f"[bgm] synthesized {total + 0.2:.1f}s ({time.time() - t0:.1f}s)")
        mix_inputs += ["-i", "build/bgm.wav"]
        fo_st = max(0.0, total - 3.4)
        af.append(f"[{nv}:a]aresample=44100,volume=0.075,atrim=0:{total:.3f},afade=t=in:st=0:d=2.0,afade=t=out:st={fo_st:.3f}:d=3.2[b]")
        labels.append("[b]")
    af.append("".join(labels) + f"amix=inputs={len(labels)}:duration=longest:normalize=0,"
              f"alimiter=limit=0.95,aresample=48000[aout]")
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"] + mix_inputs + [
        "-filter_complex", ";".join(af), "-map", "[aout]", "-t", f"{total:.3f}", "-c:a", "pcm_s16le", "-ac", "2", "build/mix_raw.wav"]
    run(cmd, cwd=base)
    # two-pass loudnorm -> -14 LUFS, -1.5 dBTP, stereo 44.1k
    tp = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", "build/mix_raw.wav", "-af",
                         "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
                        cwd=base, capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", tp.stderr or "", re.S)
    if m:
        st = json.loads(m.group(0))
        af2 = (f"loudnorm=I=-14:TP=-1.5:LRA=11:measured_I={st['input_i']}:measured_TP={st['input_tp']}:"
               f"measured_LRA={st['input_lra']}:measured_thresh={st['input_thresh']}:offset={st['target_offset']}:linear=true,aresample=48000")
    else:
        af2 = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"
    run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", "build/mix_raw.wav", "-af", af2,
         "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", "build/mix.wav"], cwd=base)
    print("[mix] audio ready (two-pass loudnorm -> -14 LUFS)")

    # ---- 7) mux (H.264 copy + AAC-LC 48 kHz stereo 192 kbps, faststart, audio as default track)
    out_mp4 = outd / f"{story.get('slug', base.name)}_demo.mp4"
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", "build/video.mp4", "-i", "build/mix.wav",
           "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "192k",
           "-ar", "48000", "-ac", "2", "-movflags", "+faststart", "-shortest",
           "-disposition:a:0", "default", "-metadata", f"title={story['title']}", "-metadata", f"artist={story['author']}",
           str(out_mp4.relative_to(base))]
    run(cmd, cwd=base)
    cover = outd / "cover.jpg"
    run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-ss", "1.4", "-i", out_mp4.relative_to(base),
         "-frames:v", "1", "-q:v", "2", str(cover.relative_to(base))], cwd=base)
    print(f"\n[done] {out_mp4}  ({total:.2f}s, {out_mp4.stat().st_size / 1024 / 1024:.2f} MB)")

if __name__ == "__main__":
    main()
