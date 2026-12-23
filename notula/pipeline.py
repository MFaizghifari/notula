"""Process a recorded meeting folder: transcribe both tracks, write the
minute-by-minute transcript, generate the structured minutes, and build
the HTML viewer pages."""

import json
import subprocess
import tempfile
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

from . import mom, render, transcribe


def process_meeting(folder: Path, cfg: dict, progress=None) -> dict:
    """Returns {"transcript": Path, "notulen": Path | None, "error": str | None}."""

    def report(msg):
        if progress:
            progress(msg)

    meta_path = folder / "meta.json"
    meta = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    name = meta.get("name") or folder.name
    started_at = meta.get("started_at") or ""

    label_mic = cfg.get("label_mic", "Saya")
    label_sys = cfg.get("label_system", "Peserta")

    report("Transkripsi mikrofon…")
    mic_segs = transcribe.transcribe_track(folder / "mic.wav", label_mic, cfg, progress)
    report("Transkripsi audio sistem…")
    sys_segs = transcribe.transcribe_track(folder / "system.wav", label_sys, cfg, progress)
    segments = transcribe.merge_tracks(mic_segs, sys_segs)

    duration = max((s.end for s in segments), default=0.0)
    meta_line = f"**Waktu:** {started_at} · **Durasi:** {transcribe.fmt_ts(duration)}"

    transcript_path = folder / "transcript.md"
    transcript_path.write_text(
        transcribe.transcript_markdown(name, started_at, segments), encoding="utf-8"
    )
    (folder / "segments.json").write_text(
        json.dumps(
            [
                {"start": round(s.start, 2), "end": round(s.end, 2),
                 "speaker": s.speaker, "text": s.text}
                for s in segments
            ],
            ensure_ascii=False,
            indent=1,
        )
    )
    report("Transkrip selesai")

    result = {"transcript": transcript_path, "notulen": None, "page": None, "error": None}

    notulen_md = None
    if not segments:
        result["error"] = "Tidak ada ucapan terdeteksi"
    else:
        report("Menyusun notulen (LLM)…")
        try:
            notulen_md = mom.generate_mom(
                name, meta_line, transcribe.transcript_plain(segments), cfg
            )
            (folder / "notulen.md").write_text(notulen_md, encoding="utf-8")
            result["notulen"] = folder / "notulen.md"
            report("Notulen selesai")
        except Exception as e:
            result["error"] = f"Notulen gagal: {e}"

    report("Menyiapkan audio & halaman…")
    audio_file = _mixdown(folder)
    meta = _update_meta(meta_path, meta, duration, processed=True)
    try:
        result["page"] = render.render_meeting(folder, meta, segments, notulen_md, audio_file)
        render.build_index(folder.parent)
    except Exception as e:
        if not result["error"]:
            result["error"] = f"Halaman gagal dibuat: {e}"
    return result


def _mixdown(folder: Path) -> str | None:
    """Mix mic + system into one compact meeting.m4a for the viewer's tape
    bar. Falls back to whichever WAV exists if afconvert is unavailable."""
    out = folder / "meeting.m4a"
    tracks = [
        transcribe.load_wav(folder / n) for n in ("mic.wav", "system.wav")
    ]
    tracks = [t for t in tracks if t is not None and len(t)]
    if not tracks:
        return None
    length = max(len(t) for t in tracks)
    mix = np.zeros(length, dtype=np.float32)
    for t in tracks:
        mix[: len(t)] += t
    peak = float(np.max(np.abs(mix))) or 1.0
    if peak > 1.0:
        mix /= peak
    pcm = (mix * 32767).astype("<i2")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with wave.open(str(tmp_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(transcribe.SAMPLE_RATE)
            w.writeframes(pcm.tobytes())
        proc = subprocess.run(
            ["afconvert", "-f", "m4af", "-d", "aac", "-b", "48000",
             str(tmp_path), str(out)],
            capture_output=True,
        )
        if proc.returncode == 0 and out.exists():
            return out.name
    except OSError:
        pass
    finally:
        tmp_path.unlink(missing_ok=True)
    for n in ("mic.wav", "system.wav"):
        if (folder / n).exists():
            return n
    return None


def _update_meta(meta_path: Path, meta: dict, duration: float, processed: bool) -> dict:
    meta = dict(meta)
    meta["duration_seconds"] = round(duration)
    meta["processed"] = processed
    meta["processed_at"] = datetime.now().isoformat(timespec="seconds")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return meta
