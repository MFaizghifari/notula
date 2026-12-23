"""Notula — menu-bar meeting recorder.

Klik ▶︎ Mulai Rekaman → beri nama rapat → Notula merekam mikrofon + audio
sistem. Klik ■ Berhenti → transkrip menit-per-menit + notulen terstruktur
(ringkasan, keputusan, action items) ditulis ke folder rapat."""

import json
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import rumps

from . import hotkey, panels, server
from .config import load_config
from .pipeline import process_meeting
from .recorder import MeetingRecorder

IDLE_TITLE = "◎"
REC_TITLE = "🔴"


def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]', "", name).strip()
    return name or "Rapat"


class NotulaApp(rumps.App):
    def __init__(self):
        super().__init__(IDLE_TITLE, quit_button=None)
        self.cfg = load_config()
        self.recorder = None
        self.record_started = None
        self.meeting_name = ""
        self.processing = False
        self.name_panel = panels.NamePanel()
        self.pill = panels.RecordPill(
            on_stop=self._pill_stop, on_minimize=self._pill_minimized
        )
        # True while the pill is collapsed to its tiny dot: the menu-bar
        # icon also stays neutral so a shared screen shows no timer
        self.stealth = False

        self.item_toggle = rumps.MenuItem("▶︎ Mulai Rekaman", callback=self.toggle)
        self.item_status = rumps.MenuItem("Siap merekam")
        self.item_status.set_callback(None)
        self.item_dashboard = rumps.MenuItem("Buka Dashboard", callback=self.open_dashboard)
        self.item_open = rumps.MenuItem("Buka Folder Notula", callback=self.open_folder)
        self.item_last = rumps.MenuItem("Buka Rapat Terakhir", callback=self.open_last)
        self.item_reprocess = rumps.MenuItem(
            "Proses Ulang Rapat Terakhir", callback=self.reprocess_last
        )
        self.menu = [
            self.item_toggle,
            self.item_status,
            None,
            self.item_dashboard,
            self.item_open,
            self.item_last,
            self.item_reprocess,
            None,
            rumps.MenuItem("Quit Notula", callback=rumps.quit_application),
        ]
        self.timer = rumps.Timer(self._tick, 1)

        # dashboard at a stable, bookmarkable address
        self.httpd = server.start(self.out_dir, self.cfg.get("serve_port", 4321))
        # global toggle (default ⌃⌘N); callback hops to the main thread
        hotkey.start_listener(self.cfg.get("hotkey", "<ctrl>+<cmd>+n"), self._hotkey_toggle)

    @property
    def dashboard_url(self) -> str:
        return f"http://localhost:{self.cfg.get('serve_port', 4321)}/"

    def _hotkey_toggle(self):
        from PyObjCTools import AppHelper

        AppHelper.callAfter(self._hotkey_toggle_main)

    def _hotkey_toggle_main(self):
        if self.processing:
            self._notify("Sedang memproses", "Tunggu notulen selesai dulu ya.")
            return
        if self.name_panel.visible:
            # hotkey pressed again while the name panel is up = start now
            self.name_panel.submit_direct()
            return
        if self.recorder is None:
            self.start_recording(via_hotkey=True)
        else:
            self.stop_recording()

    def _pill_stop(self):
        if self.recorder is not None and not self.processing:
            self.stop_recording()

    def _pill_minimized(self, minimized):
        self.stealth = minimized
        if minimized:
            self.title = IDLE_TITLE

    # ------------------------------------------------------------- helpers
    @property
    def out_dir(self) -> Path:
        return Path(self.cfg["output_dir"]).expanduser()

    def _notify(self, title, message):
        try:
            rumps.notification("Notula", title, message)
        except Exception:
            pass

    def _set_status(self, text):
        self.item_status.title = text

    def _meeting_folders(self):
        if not self.out_dir.exists():
            return []
        return sorted(
            (p for p in self.out_dir.iterdir() if p.is_dir() and (p / "meta.json").exists()),
            key=lambda p: p.name,
        )

    # ------------------------------------------------------------- actions
    def toggle(self, _):
        if self.processing:
            self._notify("Sedang memproses", "Tunggu notulen selesai dulu ya.")
            return
        if self.recorder is None:
            self.start_recording()
        else:
            self.stop_recording()

    def start_recording(self, via_hotkey: bool = False):
        """Show the floating name panel; recording begins from its callback
        (non-modal — a nonactivating key panel is the only input a menu-bar
        app can reliably type into on macOS 14+)."""
        auto_name = f"Rapat {datetime.now().strftime('%H.%M')}"

        def on_submit(name):
            if name is not None:
                self._begin_recording(_safe_name(name), via_hotkey)

        self.name_panel.show(auto_name, on_submit)

    def _begin_recording(self, name: str, via_hotkey: bool = False):
        if self.recorder is not None or self.processing:
            return
        now = datetime.now()
        folder = self.out_dir / f"{now.strftime('%Y-%m-%d %H%M')} {name}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "meta.json").write_text(
            json.dumps(
                {
                    "name": name,
                    "started_at": now.strftime("%Y-%m-%d %H:%M WIB"),
                    "processed": False,
                },
                indent=2,
                ensure_ascii=False,
            )
        )

        self.recorder = MeetingRecorder(folder)
        try:
            self.recorder.start()
        except Exception as e:
            self.recorder = None
            self._notify("Gagal mulai merekam", str(e))
            return

        self.record_started = time.time()
        self.meeting_name = name
        self.item_toggle.title = "■ Berhenti && Buat Notulen"
        self._set_status(f"Merekam: {name}")
        self.timer.start()
        rec = self.recorder
        self.pill.show_recording(name, level_source=lambda: rec.mic.level)
        if via_hotkey:
            self._notify("Merekam", f"{name} — tekan hotkey lagi untuk berhenti.")

        # The audiocap helper exits within ~1 s if Screen Recording
        # permission is missing — check shortly after start so the user
        # knows participant audio isn't being captured.
        def check_system(rec=self.recorder, label=name):
            time.sleep(3)
            if self.recorder is rec and not rec.system.running:
                self._set_status(f"Merekam (mic saja): {label}")
                self._notify(
                    "Audio peserta TIDAK terekam",
                    "Beri izin Screen Recording ke aplikasi ini "
                    "(System Settings → Privacy & Security → Screen & System "
                    "Audio Recording), lalu mulai ulang rekaman.",
                )

        threading.Thread(target=check_system, daemon=True).start()

    def stop_recording(self):
        rec, self.recorder = self.recorder, None
        self.record_started = None
        self.stealth = False
        self.timer.stop()
        self.title = IDLE_TITLE
        self.item_toggle.title = "▶︎ Mulai Rekaman"
        self._set_status("Menyimpan rekaman…")
        self.pill.set_processing("Membuat notulen…")
        self.processing = True

        def progress(text):
            self._set_status(text)
            self.pill.set_processing(text)

        def work():
            import sys

            try:
                print("stop: recorder…", file=sys.stderr, flush=True)
                rec.stop()
                progress("Memproses transkrip…")
                print("stop: processing…", file=sys.stderr, flush=True)
                result = process_meeting(rec.folder, self.cfg, progress=progress)
                print("stop: done", file=sys.stderr, flush=True)
                if result["error"] and not result["notulen"]:
                    self._notify("Selesai dengan catatan", result["error"])
                else:
                    self._notify("Notulen siap", rec.folder.name)
                self._open_result(rec.folder, result)
            except Exception as e:
                self._notify("Gagal memproses", str(e))
                self._set_status(f"Error: {e}")
            else:
                self._set_status("Siap merekam")
            finally:
                self.processing = False
                self.pill.hide()

        threading.Thread(target=work, daemon=True).start()

    def _tick(self, _):
        if self.record_started is None:
            return
        elapsed = int(time.time() - self.record_started)
        m, s = divmod(elapsed, 60)
        h, m = divmod(m, 60)
        clock = f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
        self.title = IDLE_TITLE if self.stealth else f"{REC_TITLE} {clock}"
        self.pill.set_time(clock, self.meeting_name)

    def _page_url(self, folder: Path) -> str:
        from urllib.parse import quote

        return self.dashboard_url + quote(folder.name) + "/rapat.html"

    def _open_result(self, folder: Path, result: dict):
        page = result.get("page")
        if page and Path(page).exists():
            subprocess.run(["open", self._page_url(folder)], check=False)
        else:
            subprocess.run(["open", str(folder)], check=False)

    def open_dashboard(self, _):
        from . import render

        render.build_index(self.out_dir)
        subprocess.run(["open", self.dashboard_url], check=False)

    def open_folder(self, _):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["open", str(self.out_dir)], check=False)

    def open_last(self, _):
        folders = self._meeting_folders()
        if not folders:
            self._notify("Belum ada rapat", "Mulai rekaman pertamamu dulu.")
            return
        last = folders[-1]
        if (last / "rapat.html").exists():
            subprocess.run(["open", self._page_url(last)], check=False)
        else:
            subprocess.run(["open", str(last)], check=False)

    def reprocess_last(self, _):
        if self.processing:
            self._notify("Sedang memproses", "Tunggu proses sebelumnya selesai.")
            return
        folders = self._meeting_folders()
        if not folders:
            self._notify("Belum ada rapat", "Tidak ada rekaman untuk diproses.")
            return
        folder = folders[-1]
        self.processing = True

        def work():
            try:
                self._set_status(f"Proses ulang: {folder.name}")
                result = process_meeting(folder, self.cfg, progress=self._set_status)
                if result["error"] and not result["notulen"]:
                    self._notify("Selesai dengan catatan", result["error"])
                else:
                    self._notify("Notulen siap", folder.name)
                self._open_result(folder, result)
            except Exception as e:
                self._notify("Gagal memproses", str(e))
            finally:
                self.processing = False
                self._set_status("Siap merekam")

        threading.Thread(target=work, daemon=True).start()


def _ensure_info_plist():
    """rumps.notification silently breaks unless the running Python has an
    Info.plist with a CFBundleIdentifier (Suara lesson)."""
    import plistlib
    import sys

    bindir = Path(sys.executable).resolve().parent
    plist = bindir / "Info.plist"
    if plist.exists():
        return
    try:
        plist.write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "io.github.mfaizghifari.notula"})
        )
    except OSError:
        pass


def main():
    _ensure_info_plist()
    NotulaApp().run()


if __name__ == "__main__":
    main()
