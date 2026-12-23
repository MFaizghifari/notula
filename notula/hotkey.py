"""Global hotkey that toggles recording from anywhere.

Default: double-tap Right ⌘ ("double_right_cmd"). Right ⌘ *held* belongs to
Suara's Structurize skill, so Notula only reacts to two quick taps — a hold
(dictation) or a ⌘-shortcut (another key pressed during the hold) never
triggers it.

Combos like "<ctrl>+<alt>+r" are also supported. GlobalHotKeys can't be used
for those on macOS: with Option held the letter arrives as a different
character ('r' → '®') and the match never fires. Instead we track modifier
state ourselves and match the key's virtual keycode.

Suara lesson: an exception escaping a pynput callback permanently kills the
listener — everything is wrapped."""

import sys
import time

# kVK_ANSI_* virtual keycodes for the keys we allow in combos
_VK = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8,
    "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26,
    "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38,
    "k": 40, "n": 45, "m": 46,
}
_MODS = {"ctrl", "alt", "cmd", "shift"}
# side-specific aliases: "right_cmd" / "cmd_r" / "cmd_kanan" all mean right ⌘
_SIDE_ALIASES = {}
for _m in _MODS:
    for _side, _suffix in (("l", "l"), ("r", "r")):
        canon = f"{_m}_{_suffix}"
        _SIDE_ALIASES[canon] = canon
        _SIDE_ALIASES[f"{'left' if _side == 'l' else 'right'}_{_m}"] = canon
    _SIDE_ALIASES[f"{_m}_kiri"] = f"{_m}_l"
    _SIDE_ALIASES[f"{_m}_kanan"] = f"{_m}_r"
_SIDE_ALIASES["option_r"] = "alt_r"
_SIDE_ALIASES["right_option"] = "alt_r"
_SIDE_ALIASES["option_l"] = "alt_l"
_SIDE_ALIASES["left_option"] = "alt_l"


def _parse(combo: str):
    """"<ctrl>+<alt>+r" → ({"ctrl","alt"}, 15); "right_cmd+n" → ({"cmd_r"}, 45).
    Mod tokens may be generic ("cmd" = either side) or side-specific
    ("cmd_r"/"right_cmd"). Returns None if unusable."""
    mods, vk = set(), None
    for part in combo.lower().split("+"):
        part = part.strip().strip("<>")
        if part in _MODS:
            mods.add(part)
        elif part in _SIDE_ALIASES:
            mods.add(_SIDE_ALIASES[part])
        elif part in _VK:
            vk = _VK[part]
    return (mods, vk) if mods and vk is not None else None


def _mods_match(held: set, want: set) -> bool:
    """held contains side-specific names ("cmd_r"). Every wanted token must be
    satisfied (generic = either side) and nothing extra may be held."""
    remaining = set(held)
    for tok in want:
        if "_" in tok:  # side-specific
            if tok not in remaining:
                return False
            remaining.discard(tok)
        else:
            match = next((h for h in remaining if h.startswith(tok + "_")), None)
            if match is None:
                return False
            remaining.discard(match)
    return not remaining


# A tap is a press→release shorter than this, with no other key in between
TAP_SECONDS = 0.35
# Two taps at most this far apart (release→release) count as a double tap
DOUBLE_WINDOW = 0.6

_DOUBLE_KEYS = {
    "double_right_cmd": "cmd_r",
    "double_right_option": "alt_r",
    "double_right_shift": "shift_r",
}


def start_listener(combo: str, on_toggle):
    """on_toggle runs on a background thread — hop to the main thread for UI
    work. Returns True if the listener started."""
    if combo in _DOUBLE_KEYS:
        return _double_tap_listener(_DOUBLE_KEYS[combo], on_toggle)
    parsed = _parse(combo)
    if not parsed:
        print(f"hotkey '{combo}' tidak valid", file=sys.stderr, flush=True)
        return False
    want_mods, want_vk = parsed

    try:
        from pynput import keyboard
    except ImportError:
        return False

    _MOD_KEYS = {
        keyboard.Key.ctrl: "ctrl_l", keyboard.Key.ctrl_l: "ctrl_l", keyboard.Key.ctrl_r: "ctrl_r",
        keyboard.Key.alt: "alt_l", keyboard.Key.alt_l: "alt_l", keyboard.Key.alt_r: "alt_r",
        keyboard.Key.cmd: "cmd_l", keyboard.Key.cmd_l: "cmd_l", keyboard.Key.cmd_r: "cmd_r",
        keyboard.Key.shift: "shift_l", keyboard.Key.shift_l: "shift_l", keyboard.Key.shift_r: "shift_r",
    }
    held = set()

    def on_press(key):
        try:
            mod = _MOD_KEYS.get(key)
            if mod:
                held.add(mod)
                return
            vk = getattr(key, "vk", None)
            if vk == want_vk and _mods_match(held, want_mods):
                on_toggle()
        except Exception as e:  # never let the listener die
            print(f"hotkey callback error: {e}", file=sys.stderr, flush=True)

    def on_release(key):
        try:
            mod = _MOD_KEYS.get(key)
            if mod:
                held.discard(mod)
        except Exception:
            pass

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.daemon = True
    listener.start()
    return True


# Still supported via config: "double_right_cmd" etc.
def _double_tap_listener(key_name: str, on_toggle):
    try:
        from pynput import keyboard
    except ImportError:
        return False

    target = getattr(keyboard.Key, key_name)
    state = {"down_at": None, "clean": False, "last_tap": 0.0}

    def on_press(key):
        try:
            if key == target:
                state["down_at"] = time.monotonic()
                state["clean"] = True
            else:
                # any other key while held → it's a shortcut/dictation, not a tap
                state["clean"] = False
        except Exception as e:
            print(f"hotkey callback error: {e}", file=sys.stderr, flush=True)

    def on_release(key):
        try:
            if key != target:
                return
            down_at, state["down_at"] = state["down_at"], None
            if down_at is None or not state["clean"]:
                return
            now = time.monotonic()
            if now - down_at > TAP_SECONDS:
                return  # a hold (Suara's gesture), not a tap
            if now - state["last_tap"] <= DOUBLE_WINDOW:
                state["last_tap"] = 0.0
                on_toggle()
            else:
                state["last_tap"] = now
        except Exception as e:
            print(f"hotkey callback error: {e}", file=sys.stderr, flush=True)

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.daemon = True
    listener.start()
    return True
