"""Floating panels (Spotlight-style), following Suara's proven overlay
pattern: borderless NSPanel with NSWindowStyleMaskNonactivatingPanel.

The crucial trick: a nonactivating panel that overrides canBecomeKeyWindow
can receive keyboard input WITHOUT the app being activated — which is the
only reliable way for a menu-bar (accessory) app to show a typeable field
on macOS 14+, where cooperative activation silently denies activation
requests (rumps.Window's field could never be typed into).

All public methods are safe to call from any thread."""

import collections
import os
import threading
import time

import AppKit
import objc
from PyObjCTools import AppHelper

_ACCENT = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0.84, 0.20, 0.17, 1.0)

# QA escape hatch: panels are normally excluded from screen capture
# (NSWindowSharingNone); set NOTULA_CAPTURABLE=1 to allow screenshots
# while iterating on the design.
_CAPTURABLE = os.environ.get("NOTULA_CAPTURABLE") == "1"


class _KeyPanel(AppKit.NSPanel):
    """Borderless panels refuse key status unless we say otherwise."""

    def canBecomeKeyWindow(self):
        return True


class _Target(AppKit.NSObject):
    """Generic button/field target that forwards to a Python callback."""

    def initWithCallback_(self, cb):
        self = objc.super(_Target, self).init()
        if self is None:
            return None
        self._cb = cb
        return self

    def fire_(self, sender):
        try:
            self._cb()
        except Exception:
            pass


def _base_panel(width, height, clickable=True, dialog=False):
    style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
    panel = _KeyPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        AppKit.NSMakeRect(0, 0, width, height),
        style,
        AppKit.NSBackingStoreBuffered,
        False,
    )
    panel.setLevel_(AppKit.NSStatusWindowLevel)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(AppKit.NSColor.clearColor())
    panel.setIgnoresMouseEvents_(not clickable)
    panel.setHasShadow_(True)
    panel.setMovableByWindowBackground_(True)
    panel.setCollectionBehavior_(
        AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
        | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
    )
    # Invisible to screen shares/recordings (Meet, Zoom, screenshots) while
    # still visible locally — nobody watching a shared screen sees Notula.
    if not _CAPTURABLE:
        panel.setSharingType_(AppKit.NSWindowSharingNone)

    bounds = AppKit.NSMakeRect(0, 0, width, height)
    radius = 12.0 if dialog else height / 2.0
    if dialog:
        # standard macOS dialog-box look (light/dark follows the system)
        effect = AppKit.NSVisualEffectView.alloc().initWithFrame_(bounds)
        effect.setMaterial_(AppKit.NSVisualEffectMaterialPopover)
        effect.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        effect.setState_(AppKit.NSVisualEffectStateActive)
        effect.setWantsLayer_(True)
        effect.layer().setCornerRadius_(radius)
        effect.layer().setMasksToBounds_(True)
        panel.setContentView_(effect)
        return panel, effect

    # pill look: macOS 26 Liquid Glass with a dark face; frosted fallback
    glass_cls = getattr(AppKit, "NSGlassEffectView", None)
    if glass_cls is not None:
        effect = glass_cls.alloc().initWithFrame_(bounds)
        effect.setCornerRadius_(radius)
        content = AppKit.NSView.alloc().initWithFrame_(bounds)
        content.setWantsLayer_(True)
        content.layer().setBackgroundColor_(
            AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.0, 0.6).CGColor()
        )
        content.layer().setCornerRadius_(radius)
        effect.setContentView_(content)
    else:
        effect = AppKit.NSVisualEffectView.alloc().initWithFrame_(bounds)
        effect.setMaterial_(AppKit.NSVisualEffectMaterialHUDWindow)
        effect.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        effect.setState_(AppKit.NSVisualEffectStateActive)
        effect.setWantsLayer_(True)
        effect.layer().setCornerRadius_(radius)
        effect.layer().setMasksToBounds_(True)
        content = effect
    panel.setContentView_(effect)
    return panel, content


def _active_screen():
    mouse = AppKit.NSEvent.mouseLocation()
    for screen in AppKit.NSScreen.screens():
        if AppKit.NSMouseInRect(mouse, screen.frame(), False):
            return screen
    return AppKit.NSScreen.mainScreen()


def _button(title, cb, prominent=False):
    btn = AppKit.NSButton.buttonWithTitle_target_action_(title, None, None)
    target = _Target.alloc().initWithCallback_(cb)
    btn.setTarget_(target)
    btn.setAction_("fire:")
    btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
    if prominent:
        btn.setKeyEquivalent_("\r")
        if hasattr(btn, "setBezelColor_"):
            btn.setBezelColor_(_ACCENT)
    # keep the target alive for the button's lifetime
    objc.setAssociatedObject(btn, b"notula_target", target, 1)
    return btn


_W, _H = 460, 150


class NamePanel:
    """Floating "Nama rapat" input. Enter/`Mulai Rekam` submits the typed
    name, `Langsung Rekam` uses the auto name, Esc/`Batal` dismisses."""

    def __init__(self):
        self._panel = None
        self._field = None
        self._on_submit = None
        self._auto_name = ""
        self._monitor = None

    # ---- public (thread-safe)
    def show(self, auto_name: str, on_submit):
        """on_submit(name or None) is called on the main thread."""
        AppHelper.callAfter(self._show, auto_name, on_submit)

    def hide(self):
        AppHelper.callAfter(self._hide)

    def submit_direct(self):
        """Behave as if 'Langsung Rekam' was clicked (second hotkey press)."""
        AppHelper.callAfter(self._direct)

    @property
    def visible(self) -> bool:
        return self._panel is not None and self._panel.isVisible()

    # ---- main-thread internals
    def _ensure(self):
        if self._panel is not None:
            return
        panel, content = _base_panel(_W, _H, clickable=True, dialog=True)

        title = AppKit.NSTextField.labelWithString_("Nama rapat")
        title.setTextColor_(AppKit.NSColor.labelColor())
        title.setFont_(AppKit.NSFont.systemFontOfSize_weight_(15, AppKit.NSFontWeightSemibold))
        title.setFrame_(AppKit.NSMakeRect(20, _H - 34, _W - 40, 20))
        content.addSubview_(title)

        subtitle = AppKit.NSTextField.labelWithString_(
            "Contoh: Daily Standup B2C — Enter untuk mulai, Esc untuk batal."
        )
        subtitle.setTextColor_(AppKit.NSColor.secondaryLabelColor())
        subtitle.setFont_(AppKit.NSFont.systemFontOfSize_(12))
        subtitle.setFrame_(AppKit.NSMakeRect(20, _H - 54, _W - 40, 16))
        content.addSubview_(subtitle)

        field = AppKit.NSTextField.alloc().initWithFrame_(
            AppKit.NSMakeRect(20, _H - 92, _W - 40, 30)
        )
        field.setFont_(AppKit.NSFont.systemFontOfSize_(15))
        field.setBezelStyle_(AppKit.NSTextFieldRoundedBezel)
        field.setFocusRingType_(AppKit.NSFocusRingTypeNone)
        content.addSubview_(field)
        # Enter inside the field submits
        target = _Target.alloc().initWithCallback_(self._submit_typed)
        field.setTarget_(target)
        field.setAction_("fire:")
        objc.setAssociatedObject(field, b"notula_target", target, 1)

        b_cancel = _button("Batal", self._cancel)
        b_direct = _button("Langsung Rekam", self._direct)
        b_start = _button("Mulai Rekam", self._submit_typed, prominent=True)
        x = _W - 20
        for btn in (b_start, b_direct, b_cancel):
            btn.sizeToFit()
            w = max(btn.frame().size.width + 8, 90)
            x -= w
            btn.setFrame_(AppKit.NSMakeRect(x, 14, w, 30))
            x -= 8
            content.addSubview_(btn)

        self._panel = panel
        self._field = field

    def _show(self, auto_name, on_submit):
        self._ensure()
        self._auto_name = auto_name
        self._on_submit = on_submit
        self._field.setStringValue_(auto_name)
        screen = _active_screen()
        if screen is not None:
            f = screen.frame()
            vis = screen.visibleFrame()
            x = f.origin.x + (f.size.width - _W) / 2.0
            y = vis.origin.y + vis.size.height * 0.72
            self._panel.setFrameOrigin_(AppKit.NSMakePoint(x, y))
        self._panel.orderFrontRegardless()
        self._panel.makeKeyWindow()
        self._panel.makeFirstResponder_(self._field)
        self._field.selectText_(None)
        # Esc closes — a local monitor only sees events routed to our app,
        # i.e. only while this panel is key
        if self._monitor is None:
            self._monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                AppKit.NSEventMaskKeyDown, self._on_key
            )

    def _on_key(self, event):
        if event.keyCode() == 53 and self.visible:  # Esc
            self._cancel()
            return None
        return event

    def _teardown(self):
        if self._monitor is not None:
            AppKit.NSEvent.removeMonitor_(self._monitor)
            self._monitor = None
        self._hide()

    def _hide(self):
        if self._panel is not None:
            self._panel.orderOut_(None)

    def _finish(self, name):
        cb, self._on_submit = self._on_submit, None
        self._teardown()
        if cb is not None:
            cb(name)

    def _submit_typed(self):
        text = str(self._field.stringValue()).strip()
        self._finish(text or self._auto_name)

    def _direct(self):
        self._finish(self._auto_name)

    def _cancel(self):
        self._finish(None)


_PW, _PH = 400, 48
_MINI = 26

# live mic waveform
_BAR_N = 5
_BAR_W = 3.5
_BAR_GAP = 4.0
_BAR_MIN = 4.0
_BAR_MAX = 24.0
_LEVEL_FULL = 0.06  # RMS at which a bar reaches full height


def _pulse(layer):
    anim = AppKit.CABasicAnimation.animationWithKeyPath_("opacity")
    anim.setFromValue_(1.0)
    anim.setToValue_(0.30)
    anim.setDuration_(0.9)
    anim.setAutoreverses_(True)
    anim.setRepeatCount_(1e9)
    layer.addAnimation_forKey_(anim, "pulse")


def _circle_button(symbol, size, bg, cb, tooltip=None):
    btn = AppKit.NSButton.buttonWithTitle_target_action_("", None, None)
    target = _Target.alloc().initWithCallback_(cb)
    btn.setTarget_(target)
    btn.setAction_("fire:")
    objc.setAssociatedObject(btn, b"notula_target", target, 1)
    btn.setBordered_(False)
    btn.setWantsLayer_(True)
    btn.layer().setBackgroundColor_(bg.CGColor())
    btn.layer().setCornerRadius_(size / 2.0)
    image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, None)
    if image is not None:
        cfg_cls = getattr(AppKit, "NSImageSymbolConfiguration", None)
        if cfg_cls is not None:
            conf = cfg_cls.configurationWithPointSize_weight_(
                size * 0.40, AppKit.NSFontWeightBold
            )
            image = image.imageWithSymbolConfiguration_(conf)
        btn.setImage_(image)
        btn.setContentTintColor_(AppKit.NSColor.whiteColor())
    if tooltip:
        btn.setToolTip_(tooltip)
    return btn


class RecordPill:
    """Floating recording bar, styled after macOS's own "Dictating" pill:
    pulsing red dot · elapsed time · meeting name · live mic waveform ·
    minimize · round stop button. Collapses to a tiny dot; excluded from
    screen sharing in both forms."""

    def __init__(self, on_stop, on_minimize=None):
        self._panel = None
        self._mini = None
        self._time = None
        self._name = None
        self._button = None
        self._mini_btn = None
        self._dot = None
        self._bars = []
        self._spinner = None
        self._on_stop = on_stop
        self._on_minimize = on_minimize or (lambda minimized: None)
        self._minimized = False
        self._level_source = lambda: 0.0
        self._levels = collections.deque([0.0] * _BAR_N, maxlen=_BAR_N)
        self._animating = False

    # ---- public (thread-safe)
    def show_recording(self, name: str, level_source=None):
        self._level_source = level_source or (lambda: 0.0)
        AppHelper.callAfter(self._show_recording, name)

    def set_time(self, clock: str, name: str):
        AppHelper.callAfter(self._set_time, clock, name)

    def set_processing(self, text: str):
        AppHelper.callAfter(self._set_processing, text)

    def hide(self):
        AppHelper.callAfter(self._hide)

    # ---- main-thread internals
    def _ensure(self):
        if self._panel is not None:
            return
        panel, content = _base_panel(_PW, _PH, clickable=True)

        dot = AppKit.NSView.alloc().initWithFrame_(
            AppKit.NSMakeRect(20, (_PH - 10) / 2.0, 10, 10)
        )
        dot.setWantsLayer_(True)
        dot.layer().setBackgroundColor_(_ACCENT.CGColor())
        dot.layer().setCornerRadius_(5.0)
        content.addSubview_(dot)

        time_label = AppKit.NSTextField.labelWithString_("00:00")
        time_label.setTextColor_(AppKit.NSColor.whiteColor())
        time_label.setFont_(
            AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(
                13, AppKit.NSFontWeightSemibold
            )
        )
        time_label.setFrame_(AppKit.NSMakeRect(38, (_PH - 18) / 2.0 - 1, 52, 18))
        content.addSubview_(time_label)

        name_label = AppKit.NSTextField.labelWithString_("")
        name_label.setTextColor_(
            AppKit.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.62)
        )
        name_label.setFont_(AppKit.NSFont.systemFontOfSize_(13))
        name_label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        name_label.setFrame_(
            AppKit.NSMakeRect(90, (_PH - 18) / 2.0 - 1, 180, 18)
        )
        content.addSubview_(name_label)

        # live mic waveform, right-aligned before the buttons
        bars_right = _PW - 16 - 30 - 8 - 24 - 12
        for i in range(_BAR_N):
            x = bars_right - (_BAR_N - i) * (_BAR_W + _BAR_GAP) + _BAR_GAP
            bar = AppKit.NSView.alloc().initWithFrame_(
                AppKit.NSMakeRect(x, (_PH - _BAR_MIN) / 2.0, _BAR_W, _BAR_MIN)
            )
            bar.setWantsLayer_(True)
            bar.layer().setBackgroundColor_(_ACCENT.CGColor())
            bar.layer().setCornerRadius_(_BAR_W / 2.0)
            content.addSubview_(bar)
            self._bars.append(bar)

        mini_btn = _circle_button(
            "minus",
            24,
            AppKit.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.14),
            self._minimize,
            "Kecilkan jadi titik (ikon menu bar ikut netral)",
        )
        mini_btn.setFrame_(AppKit.NSMakeRect(_PW - 16 - 30 - 8 - 24, (_PH - 24) / 2.0, 24, 24))
        content.addSubview_(mini_btn)

        stop_btn = _circle_button(
            "stop.fill", 30, _ACCENT, self._stop_clicked, "Berhenti & buat notulen"
        )
        stop_btn.setFrame_(AppKit.NSMakeRect(_PW - 16 - 30, (_PH - 30) / 2.0, 30, 30))
        content.addSubview_(stop_btn)

        spinner = AppKit.NSProgressIndicator.alloc().initWithFrame_(
            AppKit.NSMakeRect(18, (_PH - 18) / 2.0, 18, 18)
        )
        spinner.setStyle_(AppKit.NSProgressIndicatorStyleSpinning)
        spinner.setControlSize_(AppKit.NSControlSizeSmall)
        spinner.setDisplayedWhenStopped_(False)
        spinner.setAppearance_(
            AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
        )
        content.addSubview_(spinner)

        # the collapsed form: a tiny click-to-expand dot
        mini, mini_content = _base_panel(_MINI, _MINI, clickable=True)
        inner = AppKit.NSView.alloc().initWithFrame_(
            AppKit.NSMakeRect((_MINI - 8) / 2.0, (_MINI - 8) / 2.0, 8, 8)
        )
        inner.setWantsLayer_(True)
        inner.layer().setBackgroundColor_(_ACCENT.CGColor())
        inner.layer().setCornerRadius_(4.0)
        _pulse(inner.layer())
        mini_content.addSubview_(inner)
        mini_dot = AppKit.NSButton.buttonWithTitle_target_action_("", None, None)
        target = _Target.alloc().initWithCallback_(self._expand)
        mini_dot.setTarget_(target)
        mini_dot.setAction_("fire:")
        objc.setAssociatedObject(mini_dot, b"notula_target", target, 1)
        mini_dot.setBordered_(False)
        mini_dot.setTransparent_(True)
        mini_dot.setFrame_(AppKit.NSMakeRect(0, 0, _MINI, _MINI))
        mini_dot.setToolTip_("Notula sedang merekam — klik untuk membesarkan")
        mini_content.addSubview_(mini_dot)

        self._panel = panel
        self._mini = mini
        self._time = time_label
        self._name = name_label
        self._button = stop_btn
        self._mini_btn = mini_btn
        self._dot = dot
        self._spinner = spinner

    def _place(self):
        screen = _active_screen()
        if screen is None:
            return
        f = screen.frame()
        vis = screen.visibleFrame()
        x = f.origin.x + f.size.width - _PW - 16
        y = vis.origin.y + vis.size.height - _PH - 8
        self._panel.setFrameOrigin_(AppKit.NSMakePoint(x, y))

    def _show_recording(self, name):
        self._ensure()
        self._minimized = False
        self._mini.orderOut_(None)
        self._spinner.stopAnimation_(None)
        self._dot.setHidden_(False)
        self._time.setHidden_(False)
        self._button.setHidden_(False)
        self._mini_btn.setHidden_(False)
        for b in self._bars:
            b.setHidden_(False)
        self._time.setStringValue_("00:00")
        self._name.setStringValue_(name)
        self._name.setFrame_(AppKit.NSMakeRect(90, (_PH - 18) / 2.0 - 1, 180, 18))
        self._dot.layer().removeAnimationForKey_("pulse")
        _pulse(self._dot.layer())
        self._place()
        self._panel.orderFrontRegardless()
        if not self._animating:
            self._animating = True
            threading.Thread(target=self._anim_loop, daemon=True).start()

    def _set_time(self, clock, name):
        if self._time is not None:
            self._time.setStringValue_(clock)
        if self._name is not None and not self._name.isHidden():
            self._name.setStringValue_(name)

    def _set_processing(self, text):
        self._ensure()
        self._animating = False
        if self._minimized:
            return  # stay tiny until everything is done
        self._dot.setHidden_(True)
        self._time.setHidden_(True)
        self._button.setHidden_(True)
        self._mini_btn.setHidden_(True)
        for b in self._bars:
            b.setHidden_(True)
        self._spinner.startAnimation_(None)
        self._name.setFrame_(AppKit.NSMakeRect(46, (_PH - 18) / 2.0 - 1, _PW - 62, 18))
        self._name.setStringValue_(text)
        self._panel.orderFrontRegardless()

    def _minimize(self):
        self._minimized = True
        self._panel.orderOut_(None)
        screen = _active_screen()
        if screen is not None:
            f = screen.frame()
            vis = screen.visibleFrame()
            self._mini.setFrameOrigin_(
                AppKit.NSMakePoint(
                    f.origin.x + f.size.width - _MINI - 10,
                    vis.origin.y + vis.size.height - _MINI - 8,
                )
            )
        self._mini.orderFrontRegardless()
        self._on_minimize(True)

    def _expand(self):
        self._minimized = False
        self._mini.orderOut_(None)
        self._place()
        self._panel.orderFrontRegardless()
        self._on_minimize(False)

    def _stop_clicked(self):
        try:
            self._on_stop()
        except Exception:
            pass

    def _hide(self):
        self._animating = False
        if self._spinner is not None:
            self._spinner.stopAnimation_(None)
        if self._panel is not None:
            self._panel.orderOut_(None)
        if self._mini is not None:
            self._mini.orderOut_(None)
        self._minimized = False

    # ---- waveform animation (Suara overlay pattern)
    def _anim_loop(self):
        while self._animating:
            try:
                level = float(self._level_source())
            except Exception:
                level = 0.0
            self._levels.append(min(1.0, level / _LEVEL_FULL))
            AppHelper.callAfter(self._bars_tick)
            time.sleep(0.06)

    def _bars_tick(self):
        if not self._animating:
            return
        for bar, level in zip(self._bars, self._levels):
            h = _BAR_MIN + (_BAR_MAX - _BAR_MIN) * level
            frame = bar.frame()
            bar.setFrame_(
                AppKit.NSMakeRect(frame.origin.x, (_PH - h) / 2.0, _BAR_W, h)
            )
