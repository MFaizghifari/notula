"""Transcribe the two meeting tracks (mic = user, system = other participants)
with mlx-whisper and merge them into one time-ordered, minute-grouped
transcript."""

import re
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
# Below this RMS a segment's audio span is treated as silence — Whisper
# hallucinates phrases like "Terima kasih." on empty audio.
SILENCE_RMS = 0.0025


@dataclass
class Segment:
    start: float
    end: float
    speaker: str
    text: str


def load_wav(path: Path) -> np.ndarray | None:
    try:
        with wave.open(str(path), "rb") as w:
            if w.getnframes() == 0:
                return None
            raw = w.readframes(w.getnframes())
        audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32767.0
        return audio
    except (OSError, wave.Error, EOFError):
        return None


def speech_regions(audio: np.ndarray) -> list[tuple[int, int]]:
    """Energy-based VAD: (start, end) sample ranges that contain speech.

    Whisper's own seek logic drifts badly on silence-heavy long recordings
    (wrong timestamps) and hallucinates on silent windows, so we only ever
    hand it regions that actually contain sound."""
    frame = int(0.05 * SAMPLE_RATE)
    n_frames = len(audio) // frame
    if n_frames == 0:
        return []
    rms = np.sqrt(np.mean(audio[: n_frames * frame].reshape(n_frames, frame) ** 2, axis=1))
    active = rms > SILENCE_RMS

    # merge active frames into regions, bridging gaps < 1 s
    regions = []
    start = None
    gap = 0
    max_gap = int(1.0 / 0.05)
    for i, on in enumerate(active):
        if on:
            if start is None:
                start = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= max_gap:
                regions.append((start, i - gap + 1))
                start, gap = None, 0
    if start is not None:
        regions.append((start, n_frames))

    out = []
    pad = int(0.25 * SAMPLE_RATE)
    for s_f, e_f in regions:
        s = max(0, s_f * frame - pad)
        e = min(len(audio), e_f * frame + pad)
        if e - s >= int(0.4 * SAMPLE_RATE):  # ignore blips
            out.append((s, e))
    return out


def transcribe_track(path: Path, speaker: str, cfg: dict, progress=None) -> list[Segment]:
    audio = load_wav(path)
    if audio is None or len(audio) < SAMPLE_RATE:
        return []

    import mlx_whisper

    language = None if cfg.get("language", "auto") == "auto" else cfg["language"]
    model = cfg.get("local_model", "mlx-community/whisper-large-v3-turbo")
    regions = speech_regions(audio)
    segments = []
    for idx, (s, e) in enumerate(regions):
        if progress:
            progress(f"Transkripsi {path.stem} {idx + 1}/{len(regions)}…")
        offset = s / SAMPLE_RATE
        result = mlx_whisper.transcribe(
            audio[s:e],
            path_or_hf_repo=model,
            language=language,  # None → Whisper detects per region (EN/ID mix)
            initial_prompt=cfg.get("prompt") or None,
            # Feeding earlier output back into the decoder is the main cause
            # of repetition loops on Indonesian audio.
            condition_on_previous_text=False,
        )
        for seg in result.get("segments") or []:
            text = _clean(seg["text"], cfg)
            if not text:
                continue
            # Hallucination guard: model confidence + actual audio energy
            if seg.get("no_speech_prob", 0.0) > 0.75 and seg.get("avg_logprob", 0.0) < -0.8:
                continue
            a = s + int(seg["start"] * SAMPLE_RATE)
            b = min(s + int(seg["end"] * SAMPLE_RATE), e)
            span = audio[a:b]
            if len(span) == 0 or float(np.sqrt(np.mean(span**2))) < SILENCE_RMS:
                continue
            segments.append(Segment(offset + seg["start"], offset + seg["end"], speaker, text))
    return segments


def _clean(text: str, cfg: dict) -> str:
    text = text.strip()
    # Collapse "word word word word ..." repetition loops
    for n in (3, 2, 1):
        pattern = rf"\b((?:\S+\s+){{{n - 1}}}\S+)(?:\s+\1){{3,}}"
        text = re.sub(pattern, r"\1", text, flags=re.IGNORECASE)
    for wrong, right in cfg.get("replacements", {}).items():
        text = re.sub(re.escape(wrong), right, text, flags=re.IGNORECASE)
    return text if any(c.isalnum() for c in text) else ""


def merge_tracks(mic: list[Segment], system: list[Segment]) -> list[Segment]:
    """Time-ordered merge. When the mic segment is also audible in the system
    track (echo from speakers without headphones), both appear — that's
    acceptable; the LLM step handles the redundancy."""
    return sorted(mic + system, key=lambda s: s.start)


def fmt_ts(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def transcript_markdown(meeting_name: str, started_at: str, segments: list[Segment]) -> str:
    """Minute-by-minute transcript: segments grouped under a heading per
    minute of meeting time."""
    lines = [
        f"# Transkrip — {meeting_name}",
        "",
        f"**Waktu mulai:** {started_at}",
        "",
    ]
    if not segments:
        lines.append("_Tidak ada ucapan terdeteksi._")
        return "\n".join(lines) + "\n"

    current_minute = -1
    for seg in segments:
        minute = int(seg.start // 60)
        if minute != current_minute:
            current_minute = minute
            lines.append("")
            lines.append(f"## Menit {fmt_ts(minute * 60)}")
        lines.append(f"- `{fmt_ts(seg.start)}` **{seg.speaker}:** {seg.text}")
    return "\n".join(lines) + "\n"


def transcript_plain(segments: list[Segment]) -> str:
    """Compact labeled transcript used as LLM input."""
    return "\n".join(f"[{fmt_ts(s.start)}] {s.speaker}: {s.text}" for s in segments)
