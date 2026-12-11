"""Global hotkeys (work while the game / OBS has focus) via the Windows RegisterHotKey API.

A background thread owns the registrations and runs a message loop; each press calls
on_press(action) from that thread (the UI hands it over to its own thread through a queue).
Combos are strings like "Ctrl+Alt+M" (modifiers Ctrl / Alt / Shift / Win + one key).
"""
import ctypes
import os
import threading

# action -> label shown in the settings
ACTIONS = {
    "mode_next": "Next mode (Disabled → Silenced → Custom)",
    "mode_disabled": "Mode: Disabled",
    "mode_silenced": "Mode: Silenced Music",
    "mode_custom": "Mode: Custom Music",
    "volume_up": "Output volume up (5 %)",
    "volume_down": "Output volume down (5 %)",
    "custom_up": "Custom music volume up (10 %)",
    "custom_down": "Custom music volume down (10 %)",
    "skip": "Skip the shuffled song",
}
DEFAULTS = {"mode_next": "Ctrl+Alt+M", "volume_up": "Ctrl+Alt+Up", "volume_down": "Ctrl+Alt+Down",
            "skip": "Ctrl+Alt+N"}

MODS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
NAMED = {"up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "space": 0x20, "enter": 0x0D,
         "tab": 0x09, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D,
         "delete": 0x2E, "pause": 0x13, "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE,
         "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62, "numpad3": 0x63, "numpad4": 0x64,
         "numpad5": 0x65, "numpad6": 0x66, "numpad7": 0x67, "numpad8": 0x68, "numpad9": 0x69}
# tkinter keysym -> our key name (for recording a combo in the settings)
TK_KEYS = {"Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right", "space": "Space",
           "Return": "Enter", "Tab": "Tab", "Home": "Home", "End": "End", "Prior": "PageUp",
           "Next": "PageDown", "Insert": "Insert", "Delete": "Delete", "Pause": "Pause",
           "plus": "Plus", "equal": "Plus", "minus": "Minus", "comma": "Comma", "period": "Period"}


def parse(combo):
    """"Ctrl+Alt+M" -> (modifier flags, virtual key) or None if it isn't a valid combo."""
    if not combo:
        return None
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        return None
    mods, key = 0, parts[-1]
    for p in parts[:-1]:
        if p not in MODS:
            return None
        mods |= MODS[p]
    if len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key in NAMED:
        vk = NAMED[key]
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x6F + int(key[1:])
    else:
        return None
    return mods, vk


def from_tk(event):
    """Combo string for a tkinter <KeyPress> event, or None while only modifiers are held."""
    ks = event.keysym
    if ks in ("Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R", "Win_L", "Win_R"):
        return None
    if len(ks) == 1 and ks.isalnum():
        key = ks.upper()
    elif ks.startswith("F") and ks[1:].isdigit():
        key = ks
    elif ks.startswith("KP_") and ks[3:].isdigit():
        key = f"Numpad{ks[3:]}"
    else:
        key = TK_KEYS.get(ks)
    if key is None:
        return None
    mods = [m for m, bit in (("Ctrl", 0x4), ("Alt", 0x20000), ("Shift", 0x1)) if event.state & bit]
    return "+".join(mods + [key])


class Hotkeys:
    """Registers {action: combo}; call stop() before registering a new set."""

    def __init__(self, bindings, on_press, log=print):
        self.on_press = on_press
        self.log = log
        self.failed = []                 # combos Windows refused (in use by another program)
        self._tid = None
        self._ready = threading.Event()
        self._thread = None
        if os.name != "nt":
            return
        self._bindings = {a: c for a, c in bindings.items() if c and parse(c)}
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(2)

    def _run(self):
        from ctypes import wintypes
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        self._tid = k32.GetCurrentThreadId()
        ids = {}
        for i, (action, combo) in enumerate(self._bindings.items(), start=1):
            mods, vk = parse(combo)
            if u32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                ids[i] = action
            else:
                self.failed.append(combo)
        if self.failed and self.log:
            self.log(f"hotkeys: couldn't register {', '.join(self.failed)} (used by another program?)")
        self._ready.set()
        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in ids:
                try:
                    self.on_press(ids[msg.wParam])
                except Exception:                  # noqa: BLE001 - never kill the hotkey thread
                    pass
        for i in ids:
            u32.UnregisterHotKey(None, i)

    def stop(self):
        if self._tid is not None:
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(timeout=2)
            self._tid = None
