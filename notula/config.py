import json
from pathlib import Path

CONFIG_DIR = Path.home() / ".notula"
CONFIG_PATH = CONFIG_DIR / "config.json"
SUARA_CONFIG = Path.home() / ".suara" / "config.json"

DEFAULTS = {
    # Where meeting folders are created
    "output_dir": str(Path.home() / "Documents" / "Notula"),
    # "auto" detects per speech region (handles ID meetings with EN
    # code-switching); force "id"/"en" if detection ever misbehaves
    "language": "auto",
    "local_model": "mlx-community/whisper-large-v3-turbo",
    # LLM that writes the minutes: groq is primary, gemini fallback
    "mom_model": "openai/gpt-oss-120b",
    "gemini_mom_model": "gemini-3.1-flash-lite",
    "groq_api_key": "",
    "gemini_api_key": "",
    # Speaker labels for the two tracks
    "label_mic": "Saya",
    "label_system": "Peserta",
    # Global toggle: ⌃⌘N (Control + Command + N) — no standard app uses it,
    # so there's no New-Window side effect. Also accepts side-specific combos
    # ("right_cmd+n") or "double_right_cmd". Recording starts with an
    # auto-generated name.
    "hotkey": "<ctrl>+<cmd>+n",
    # The dashboard lives at http://localhost:<serve_port>
    "serve_port": 4321,
    # Bias prompt fed to Whisper — must read like a natural transcript,
    # NOT instructions (those cause repetition loops)
    "prompt": (
        "Oke, jadi hari ini kita review progress dulu, and then I will "
        "share the update about the project timeline."
    ),
    "replacements": {
        # "yang terdengar Whisper": "yang ingin ditulis"
        "git hub": "GitHub",
    },
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except (json.JSONDecodeError, OSError):
            pass
    # Borrow API keys from Suara so they're managed in one place
    if (not cfg["groq_api_key"] or not cfg["gemini_api_key"]) and SUARA_CONFIG.exists():
        try:
            suara = json.loads(SUARA_CONFIG.read_text())
            cfg["groq_api_key"] = cfg["groq_api_key"] or suara.get("groq_api_key", "")
            cfg["gemini_api_key"] = cfg["gemini_api_key"] or suara.get("gemini_api_key", "")
        except (json.JSONDecodeError, OSError):
            pass
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    persist = {k: v for k, v in cfg.items() if k in DEFAULTS}
    CONFIG_PATH.write_text(json.dumps(persist, indent=2, ensure_ascii=False))
    CONFIG_PATH.chmod(0o600)  # holds API keys
