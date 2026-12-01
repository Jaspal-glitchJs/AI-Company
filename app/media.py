"""Free media tools for the agents, using programs on this PC:

- make_video      FFmpeg: images (+ voiceover, + captions) -> MP4 for Reels/TikTok/YouTube/LinkedIn
- edit_video      FFmpeg: trim, resize for a platform, add subtitles, add/replace music or voice, extract audio
- text_to_speech  Kokoro (local, free, natural voices; Apache-2.0) or Piper as a fallback -> MP3 voiceover
- transcribe      Groq's free Whisper API -> transcript + .srt subtitles (local whisper.cpp is blocked on this PC)
- read_scan       Tesseract OCR -> text from scanned PDFs / photos of receipts and statements
"""
from __future__ import annotations

import asyncio
import glob
import io
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx

from .db import ROOT

TOOLS_DIR = ROOT / "tools"
VOICE = TOOLS_DIR / "voices" / "en_US-lessac-medium.onnx"
KOKORO_DIR = TOOLS_DIR / "kokoro"
KOKORO_MODEL = KOKORO_DIR / "kokoro-v1.0.int8.onnx"
KOKORO_VOICES = KOKORO_DIR / "voices-v1.0.bin"
KOKORO_VOICE_LIST = {"af_heart": "US woman, warm (default)", "af_bella": "US woman, bright", "am_michael": "US man, calm",
                     "am_fenrir": "US man, deep", "bf_emma": "UK woman", "bm_george": "UK man", "bm_fable": "UK man, young"}
MOTIONS = ["auto", "zoom_in", "zoom_out", "pan", "still"]
TRANSITIONS = ["fade", "smoothleft", "circleopen", "dissolve", "slideup", "radial"]
FADE = 0.6     # seconds of overlap between two scenes
FORMATS = {"vertical": (1080, 1920), "square": (1080, 1080), "landscape": (1920, 1080)}
MEDIA_DEPTS = ["Marketing", "Executive Leadership", "Sales & Business Development"]
TRANSCRIBE_DEPTS = MEDIA_DEPTS + ["Revenue Operations & Client Success", "People, Talent & Learning",
                                  "Quality, Risk, Compliance & Legal"]
OCR_DEPTS = ["Accounting & Bookkeeping Services", "Tax Services", "Financial Services & Advisory",
             "Corporate Operations & Internal Finance", "Quality, Risk, Compliance & Legal",
             "Revenue Operations & Client Success"]
S = {"type": "string"}
I = {"type": "integer"}


def _tool(name, description, props):
    return {"name": name, "description": description, "strict": True,
            "input_schema": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}}


TOOL_DEFS = {
    "make_video": _tool("make_video", "Make an animated MP4 video from image files (e.g. from generate_image): each image "
                        "moves (zoom in/out or pan, like a camera) with smooth transitions between scenes, plus optional "
                        "voiceover/music audio file and optional subtitles (.srt) or caption text. Use file ids from "
                        "list_files; pass 0 / empty when not used. Use 'vertical' for YouTube Shorts/Reels/TikTok and "
                        "'landscape' for normal YouTube videos.",
                        {"image_file_ids": {"type": "array", "items": I},
                         "audio_file_id": {**I, "description": "0 for none"},
                         "subtitles_file_id": {**I, "description": ".srt file id, or 0"},
                         "caption": {**S, "description": "Short text burned on screen if no subtitles file, or empty"},
                         "format": {"type": "string", "enum": list(FORMATS)},
                         "seconds_per_image": {"type": "number", "description": "e.g. 4"},
                         "motion": {"type": "string", "enum": MOTIONS,
                                    "description": "auto = mix of zooms and pans (best); still = no movement"},
                         "transitions": {"type": "boolean", "description": "Smooth transitions between images"},
                         "file_name": S}),
    "edit_video": _tool("edit_video", "Edit a video or audio file: 'trim' (start/end seconds), 'resize' (to vertical/square/"
                        "landscape with padding), 'subtitles' (burn an .srt file in), 'add_audio' (replace the sound with an "
                        "audio file), 'mix_audio' (add music under the existing sound), 'extract_audio' (save the sound as MP3).",
                        {"file_id": I, "action": {"type": "string", "enum": ["trim", "resize", "subtitles", "add_audio",
                                                                              "mix_audio", "extract_audio"]},
                         "start_seconds": {"type": "number"}, "end_seconds": {"type": "number", "description": "0 = to end"},
                         "format": {"type": "string", "enum": list(FORMATS)},
                         "other_file_id": {**I, "description": "audio or .srt file for add_audio/mix_audio/subtitles, else 0"},
                         "file_name": S}),
    "text_to_speech": _tool("text_to_speech", "Turn a script into a natural English voiceover MP3 (free, made on this PC). "
                            "Voices: " + "; ".join(f"{k} = {v}" for k, v in KOKORO_VOICE_LIST.items()) + ".",
                            {"text": S, "voice": {"type": "string", "enum": list(KOKORO_VOICE_LIST)}, "file_name": S}),
    "transcribe": _tool("transcribe", "Transcribe speech in a video/audio file. Returns the text and saves an .srt "
                        "subtitles file you can burn in with edit_video.", {"file_id": I}),
    "read_scan": _tool("read_scan", "Read text from a scanned PDF or a photo (receipt, invoice, bank statement) with OCR. "
                       "Use when read_file finds no text.", {"file_id": I}),
}


def find_ffmpeg() -> str | None:
    p = shutil.which("ffmpeg")
    if p:
        return p
    hits = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe"))
    return hits[0] if hits else None


def find_tesseract() -> str | None:
    p = shutil.which("tesseract")
    if p:
        return p
    for c in (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe")):
        if os.path.exists(c):
            return c
    return None


_kokoro = None


def kokoro_ready() -> bool:
    if not (KOKORO_MODEL.exists() and KOKORO_VOICES.exists()):
        return False
    try:
        import kokoro_onnx  # noqa: F401
        return True
    except Exception:
        return False


def kokoro_wav(text: str, voice: str, path: Path) -> None:
    import wave
    import numpy as np
    global _kokoro
    if _kokoro is None:
        from kokoro_onnx import Kokoro
        _kokoro = Kokoro(str(KOKORO_MODEL), str(KOKORO_VOICES))
    lang = "en-gb" if voice.startswith("b") else "en-us"
    samples, rate = _kokoro.create(text, voice=voice if voice in KOKORO_VOICE_LIST else "af_heart", speed=1.0, lang=lang)
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def piper_ready() -> bool:
    if not VOICE.exists():
        return False
    try:
        import piper  # noqa: F401
        return True
    except Exception:
        return False


def _run(args: list[str], timeout: int = 900) -> None:
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "unknown error").strip().splitlines()[-1][:300])


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


FONT = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf"


def _sub_path(p: Path) -> str:
    # FFmpeg's subtitles filter needs C\:/path style escaping on Windows.
    return str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


class Media:
    def __init__(self, db, files, services=None, transport=None):
        self.db, self.files, self.services, self.transport = db, files, services, transport

    def available(self) -> dict[str, bool]:
        ff = bool(find_ffmpeg())
        groq_key, _ = self.db.api_key("groq")
        return {"make_video": ff, "edit_video": ff, "text_to_speech": (kokoro_ready() or piper_ready()) and ff,
                "transcribe": ff and bool(groq_key), "read_scan": bool(find_tesseract())}

    def tools_for_department(self, department: str) -> list[dict]:
        avail = self.available()
        depts = {"make_video": MEDIA_DEPTS, "edit_video": MEDIA_DEPTS, "text_to_speech": MEDIA_DEPTS,
                 "transcribe": TRANSCRIBE_DEPTS, "read_scan": OCR_DEPTS}
        return [TOOL_DEFS[n] for n, ok in avail.items() if ok and department in depts[n]]

    async def call(self, tool: str, inp: dict, *, allowed: dict, save) -> str:
        """allowed: {file_id: file row} the agent may use; save(name, bytes) -> message."""
        try:
            return await asyncio.to_thread(self._call, tool, inp, allowed, save) if tool != "transcribe" \
                else await self._transcribe(inp, allowed, save)
        except subprocess.TimeoutExpired:
            return "Error: this took too long (over 15 minutes). Try a shorter video or fewer images."
        except (RuntimeError, ValueError, OSError) as e:
            return f"Error: {e}"

    def _file(self, allowed: dict, fid) -> dict:
        f = allowed.get(int(fid or 0))
        if not f:
            raise ValueError(f"No file #{fid} on this task. Use list_files.")
        return f

    def _call(self, tool, inp, allowed, save):
        ff = find_ffmpeg()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            name = (inp.get("file_name") or tool).strip() or tool
            if tool == "text_to_speech":
                import wave
                text = (inp.get("text") or "").strip()[:6000]
                if not text:
                    return "Give the script text."
                wav = tmp / "voice.wav"
                made = False
                if kokoro_ready():
                    try:
                        kokoro_wav(text, inp.get("voice") or "af_heart", wav)
                        made = True
                    except Exception:
                        if not piper_ready():
                            raise
                if not made:
                    from piper import PiperVoice
                    with wave.open(str(wav), "wb") as w:
                        PiperVoice.load(str(VOICE)).synthesize_wav(text, w)
                mp3 = tmp / "voice.mp3"
                _run([ff, "-y", "-loglevel", "error", "-i", str(wav), "-b:a", "128k", str(mp3)])
                return save(_ext(name, ".mp3"), mp3.read_bytes())
            if tool == "make_video":
                return self._make_video(ff, tmp, inp, allowed, save, name)
            if tool == "edit_video":
                return self._edit(ff, tmp, inp, allowed, save, name)
            if tool == "read_scan":
                return self._ocr(tmp, inp, allowed)
        return f"Unknown tool {tool}"

    def _copy(self, f, tmp: Path) -> Path:
        p = tmp / f"in_{f['id']}{Path(f['name']).suffix.lower()}"
        p.write_bytes(self.files.data(f))
        return p

    def _make_video(self, ff, tmp, inp, allowed, save, name):
        ids = [i for i in (inp.get("image_file_ids") or []) if i][:30]
        if not ids:
            return "Give at least one image file id."
        w, h = FORMATS.get(inp.get("format") or "vertical", FORMATS["vertical"])
        per = max(1.5, min(20.0, float(inp.get("seconds_per_image") or 4)))
        audio_id = int(inp.get("audio_file_id") or 0)
        audio_path = self._copy(self._file(allowed, audio_id), tmp) if audio_id else None
        fade = FADE if inp.get("transitions", True) and len(ids) > 1 else 0.0
        if audio_path:   # stretch the slides so the whole voiceover fits (transitions overlap the scenes)
            per = max(per, (_duration(ff, audio_path) + 0.3 + fade * (len(ids) - 1)) / len(ids))
        motion = inp.get("motion") if inp.get("motion") in MOTIONS else "auto"
        frames = int(per * 30)
        per = frames / 30          # exact clip length, so the transitions line up
        clips = []
        for n, fid in enumerate(ids):
            src = self._copy(self._file(allowed, fid), tmp)
            if src.suffix not in (".png", ".jpg", ".jpeg", ".webp"):
                raise ValueError(f"File #{fid} is not an image.")
            out = tmp / f"clip{n}.mp4"
            vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
                  f"zoompan={motion_expr(motion, n, frames)}:d={frames}:s={w}x{h}:fps=30,format=yuv420p")
            _run([ff, "-y", "-loglevel", "error", "-i", str(src), "-vf", vf, "-frames:v", str(frames),
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", str(out)])
            clips.append(out)
        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in clips))
        joined = tmp / "joined.mp4"
        if fade:
            _run([ff, "-y", "-loglevel", "error", *sum((["-i", str(c)] for c in clips), []),
                  "-filter_complex", xfade_chain(len(clips), per, fade), "-map", "[v]",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", str(joined)])
        else:
            _run([ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)])
        final, args = tmp / "final.mp4", [ff, "-y", "-loglevel", "error", "-i", str(joined)]
        subs_id = int(inp.get("subtitles_file_id") or 0)
        if audio_path:
            args += ["-i", str(audio_path)]
        filters = []
        if subs_id:
            srt = self._copy(self._file(allowed, subs_id), tmp)
            filters.append(f"subtitles='{_sub_path(srt)}':fontsdir='{_sub_path(FONT.parent)}':"
                           "force_style='FontName=Arial,Fontsize=14,Outline=2,MarginV=60'")
        elif (inp.get("caption") or "").strip():
            cap = tmp / "caption.txt"
            cap.write_text(inp["caption"].strip()[:200], encoding="utf-8")
            filters.append(f"drawtext=fontfile='{_sub_path(FONT)}':textfile='{_sub_path(cap)}':fontcolor=white:"
                           f"fontsize={w // 22}:borderw=4:"
                           "bordercolor=black:x=(w-text_w)/2:y=h-h/6")
        if filters:
            args += ["-vf", ",".join(filters)]
        args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"]
        args += (["-map", "0:v", "-map", "1:a", "-af", "apad", "-c:a", "aac", "-shortest"] if audio_path else ["-an"])
        _run(args + [str(final)])
        return save(_ext(name, ".mp4"), final.read_bytes())

    def _edit(self, ff, tmp, inp, allowed, save, name):
        f = self._file(allowed, inp.get("file_id"))
        src = self._copy(f, tmp)
        action = inp.get("action")
        out = tmp / ("out.mp3" if action == "extract_audio" else "out" + (src.suffix if src.suffix in (".mp4", ".mov", ".mp3", ".wav", ".m4a") else ".mp4"))
        base = [ff, "-y", "-loglevel", "error"]
        if action == "trim":
            start, end = float(inp.get("start_seconds") or 0), float(inp.get("end_seconds") or 0)
            _run(base + ["-ss", str(start), "-i", str(src)] + (["-t", str(end - start)] if end > start else [])
                 + ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", str(out)])
        elif action == "resize":
            w, h = FORMATS.get(inp.get("format") or "vertical", FORMATS["vertical"])
            vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black"
            _run(base + ["-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-c:a", "copy", str(out)])
        elif action == "subtitles":
            srt = self._copy(self._file(allowed, inp.get("other_file_id")), tmp)
            _run(base + ["-i", str(src), "-vf", f"subtitles='{_sub_path(srt)}':fontsdir='{_sub_path(FONT.parent)}':"
                                                f"force_style='FontName=Arial,Fontsize=14,Outline=2'",
                         "-c:v", "libx264", "-preset", "veryfast", "-c:a", "copy", str(out)])
        elif action in ("add_audio", "mix_audio"):
            aud = self._copy(self._file(allowed, inp.get("other_file_id")), tmp)
            if action == "add_audio":
                _run(base + ["-i", str(src), "-i", str(aud), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
                             "-shortest", str(out)])
            else:
                _run(base + ["-i", str(src), "-i", str(aud), "-filter_complex",
                             "[1:a]volume=0.25[m];[0:a][m]amix=inputs=2:duration=first[a]", "-map", "0:v", "-map", "[a]",
                             "-c:v", "copy", "-c:a", "aac", str(out)])
        elif action == "extract_audio":
            _run(base + ["-i", str(src), "-vn", "-b:a", "128k", str(out)])
        else:
            return "Unknown action."
        return save(_ext(name, out.suffix), out.read_bytes())

    async def _transcribe(self, inp, allowed, save):
        f = self._file(allowed, inp.get("file_id"))
        ff, key = find_ffmpeg(), self.db.api_key("groq")[0]
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy(f, Path(tmp))
            mp3 = Path(tmp) / "audio.mp3"
            await asyncio.to_thread(_run, [ff, "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
                                           "-b:a", "48k", str(mp3)])
            data = mp3.read_bytes()
        if len(data) > 24 * 1024 * 1024:
            return "The audio is too long for the free transcription limit (about 1 hour max). Trim it first."
        async with httpx.AsyncClient(timeout=300, transport=self.transport) as c:
            r = await c.post("https://api.groq.com/openai/v1/audio/transcriptions",
                             headers={"Authorization": f"Bearer {key}"},
                             data={"model": "whisper-large-v3-turbo", "response_format": "verbose_json"},
                             files={"file": ("audio.mp3", data, "audio/mpeg")})
        if r.status_code >= 400:
            return f"Transcription error HTTP {r.status_code}: {r.text[:200]}"
        d = r.json()
        segs = d.get("segments") or []
        srt = "\n".join(f"{i}\n{_srt_time(s['start'])} --> {_srt_time(s['end'])}\n{s['text'].strip()}\n"
                        for i, s in enumerate(segs, 1))
        msg = save(_ext(Path(f["name"]).stem + " subtitles", ".srt"), srt.encode("utf-8")) if segs else "No speech found."
        text = (d.get("text") or "").strip()
        return f"{msg}\nTranscript:\n{text[:7000]}"

    def _ocr(self, tmp, inp, allowed):
        f = self._file(allowed, inp.get("file_id"))
        tess = find_tesseract()
        src = self._copy(f, tmp)
        images = []
        if src.suffix == ".pdf":
            from pypdf import PdfReader
            for pn, page in enumerate(PdfReader(io.BytesIO(src.read_bytes())).pages[:30], 1):
                for k, img in enumerate(page.images):
                    p = tmp / f"p{pn}_{k}{Path(img.name).suffix or '.png'}"
                    p.write_bytes(img.data)
                    images.append((pn, p))
            if not images:
                return "This PDF has no scanned images inside. Use read_file for its text."
        elif src.suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            images = [(1, src)]
        else:
            return "read_scan works on scanned PDFs and images."
        parts = []
        for pn, p in images:
            r = subprocess.run([tess, str(p), "stdout", "--psm", "6"], capture_output=True, text=True, timeout=300,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode != 0:
                raise RuntimeError((r.stderr or "OCR failed").strip()[:300])
            parts.append(f"--- Page {pn} ---\n{r.stdout.strip()}")
        text = "\n\n".join(parts)
        return (text[:20000] + ("\n[...truncated]" if len(text) > 20000 else "")) + \
            "\n\n[OCR text: check numbers carefully against the original before relying on them.]"


def motion_expr(motion: str, n: int, frames: int) -> str:
    """zoompan settings for scene n: a slow camera move across the image (frame counter `on`)."""
    if motion == "auto":
        motion = ["zoom_in", "pan", "zoom_out", "pan_back"][n % 4]
    elif motion == "pan" and n % 2:
        motion = "pan_back"
    t = f"on/{max(1, frames - 1)}"
    mid_x, mid_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if motion == "zoom_in":
        return f"z='1+0.15*{t}':x='{mid_x}':y='{mid_y}'"
    if motion == "zoom_out":
        return f"z='1.15-0.15*{t}':x='{mid_x}':y='{mid_y}'"
    if motion == "pan":
        return f"z='1.15':x='(iw-iw/zoom)*{t}':y='{mid_y}'"
    if motion == "pan_back":
        return f"z='1.15':x='(iw-iw/zoom)*(1-{t})':y='{mid_y}'"
    return "z='1':x='0':y='0'"


def xfade_chain(count: int, per: float, fade: float) -> str:
    """filter_complex joining `count` clips of `per` seconds with overlapping transitions, output label [v]."""
    parts, prev = [], "[0:v]"
    for k in range(1, count):
        out = "[v]" if k == count - 1 else f"[x{k}]"
        parts.append(f"{prev}[{k}:v]xfade=transition={TRANSITIONS[(k - 1) % len(TRANSITIONS)]}:"
                     f"duration={fade}:offset={k * (per - fade):.3f}{out}")
        prev = out
    return ";".join(parts)


def _duration(ff: str, path: Path) -> float:
    probe = str(Path(ff).with_name("ffprobe.exe" if ff.lower().endswith(".exe") else "ffprobe"))
    try:
        r = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1",
                            str(path)], capture_output=True, text=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return float(r.stdout.strip() or 0)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return 0.0


def _ext(name: str, ext: str) -> str:
    name = name.strip() or "output"
    return name if name.lower().endswith(ext) else name + ext
