"""Long-form meeting capture: microphone (sounddevice) + system audio
(audiocap Swift helper via ScreenCaptureKit), both streamed straight to
16 kHz mono WAV files so hour-long meetings never grow RAM."""

import signal
import struct
import subprocess
import threading
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000

AUDIOCAP = Path(__file__).resolve().parent.parent / "helpers" / "audiocap"


class MicWavRecorder:
    """Streams the default input device to a WAV file on disk."""

    def __init__(self, path: Path):
        self.path = path
        self._wav = None
        self._stream = None
        self._lock = threading.Lock()
        self.level = 0.0

    def _open_stream(self):
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            callback=self._callback,
        )
        stream.start()
        return stream

    def start(self):
        with self._lock:
            if self._stream is not None:
                return
            self._wav = wave.open(str(self.path), "wb")
            self._wav.setnchannels(1)
            self._wav.setsampwidth(2)
            self._wav.setframerate(SAMPLE_RATE)
            try:
                self._stream = self._open_stream()
            except Exception:
                # PortAudio caches the device list; a headset swap or
                # coreaudiod restart leaves it stale (-9986). Re-init once.
                try:
                    sd._terminate()
                except Exception:
                    pass
                sd._initialize()
                self._stream = self._open_stream()

    def _callback(self, indata, frames, time, status):
        pcm = (np.clip(indata[:, 0], -1.0, 1.0) * 32767).astype("<i2")
        with self._lock:
            if self._wav is not None:
                self._wav.writeframes(pcm.tobytes())
        self.level = float(np.sqrt(np.mean(indata**2)))

    def stop(self):
        with self._lock:
            if self._stream is None:
                return
            stream, self._stream = self._stream, None
        stream.stop()
        stream.close()
        with self._lock:
            if self._wav is not None:
                self._wav.close()
                self._wav = None
        self.level = 0.0


class SystemAudioRecorder:
    """Runs the audiocap helper to capture what the speakers are playing
    (the other meeting participants) into a WAV file."""

    def __init__(self, path: Path):
        self.path = path
        self._proc = None

    def start(self) -> bool:
        if not AUDIOCAP.exists():
            return False
        self._proc = subprocess.Popen(
            [str(AUDIOCAP), str(self.path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self):
        if self._proc is None:
            return
        if self._proc.poll() is None:
            self._proc.send_signal(signal.SIGINT)
            try:
                self._proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass  # zombie at worst; don't hang the pipeline
        self._proc = None
        _fix_wav_header(self.path)


def _fix_wav_header(path: Path):
    """Rewrite RIFF/data sizes from the real file size, in case the helper
    was killed before its final header patch."""
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size < 44:
        return
    data_bytes = size - 44
    with open(path, "r+b") as f:
        f.seek(4)
        f.write(struct.pack("<I", 36 + data_bytes))
        f.seek(40)
        f.write(struct.pack("<I", data_bytes))


class MeetingRecorder:
    """Records one meeting: mic + system audio into a folder."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.mic = MicWavRecorder(folder / "mic.wav")
        self.system = SystemAudioRecorder(folder / "system.wav")
        self.system_ok = False

    def start(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.mic.start()
        self.system_ok = self.system.start()

    def stop(self):
        """Each step is independent — one track failing to close must never
        leave the other (or the pipeline) hanging."""
        import sys
        import traceback

        for step, fn in (("mic", self.mic.stop), ("system", self.system.stop)):
            try:
                fn()
                print(f"recorder stop: {step} ok", file=sys.stderr, flush=True)
            except Exception:
                print(f"recorder stop: {step} FAILED", file=sys.stderr, flush=True)
                traceback.print_exc(file=sys.stderr)
