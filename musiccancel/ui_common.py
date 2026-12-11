"""Helpers shared by the UI windows (ui.py, ui_music.py, ui_config.py, ui_tools.py)."""
import os
import tkinter as tk
from tkinter import ttk

LOG_PATH = os.path.join("data", "live.log")
REC_DIR = os.path.join("data", "recordings")
HOP_MS = 250                # matcher runs every engine.HOP s
AUDIO_TYPES = [("Audio files", "*.mp3 *.flac *.wav *.ogg *.opus *.m4a *.aac *.webm"), ("All files", "*.*")]
GREY = "#555555"


def work_area(x, y):
    """(left, top, right, bottom) of the usable area (without the taskbar) of the monitor
    containing screen point (x, y)."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
        try:
            u32 = ctypes.windll.user32
            u32.MonitorFromPoint.restype = ctypes.c_void_p
            u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            u32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
            mon = u32.MonitorFromPoint(wintypes.POINT(x, y), 2)          # MONITOR_DEFAULTTONEAREST
            info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
            if u32.GetMonitorInfoW(mon, ctypes.byref(info)):
                r = info.rcWork
                return r.left, r.top, r.right, r.bottom
        except (OSError, AttributeError):
            pass
    return None


def place_near_pointer(win):
    """Show a new window where the mouse is (i.e. at the button that opened it): title bar just
    above the pointer, centered on it, kept inside that monitor's work area."""
    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    px, py = win.winfo_pointerxy()
    area = work_area(px, py) or (0, 0, win.winfo_screenwidth(), win.winfo_screenheight())
    frame_w, frame_h = w + 16, h + 39                  # Windows border + title bar
    x = min(max(area[0], px - frame_w // 2), area[2] - frame_w)
    y = min(max(area[1], py - 15), area[3] - frame_h)
    win.geometry(f"+{max(area[0], x)}+{max(area[1], y)}")
    win.deiconify()


def new_window(parent, title, modal=False):
    """A fixed-size tool window over `parent` (hidden until place_near_pointer shows it)."""
    win = tk.Toplevel(parent)
    win.withdraw()
    win.title(title)
    win.resizable(False, False)
    win.transient(parent)
    if modal:
        win.after_idle(win.grab_set)
    return win


def section(parent, text, row, columnspan=3, pady=(0, 0)):
    """Bold section heading."""
    ttk.Label(parent, text=text, style="Section.TLabel").grid(
        row=row, column=0, columnspan=columnspan, sticky="w", pady=pady)


def note(parent, text, row, columnspan=3, wrap=440, pady=(2, 0)):
    """Grey explanatory text."""
    lbl = ttk.Label(parent, text=text, style="Sub.TLabel", wraplength=wrap, justify="left")
    lbl.grid(row=row, column=0, columnspan=columnspan, sticky="w", pady=pady)
    return lbl


def open_path(path):
    """Open a folder / file in Explorer (created first if it's a missing folder)."""
    try:
        folder = path if not os.path.splitext(path)[1] else os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        os.startfile(os.path.abspath(path))
    except OSError:
        pass


def setup_styles():
    style = ttk.Style()
    if "vista" in style.theme_names():
        style.theme_use("vista")
    style.configure("Status.TLabel", font=("Segoe UI", 11, "bold"))
    style.configure("Sub.TLabel", foreground=GREY)
    style.configure("Section.TLabel", font=("Segoe UI", 9, "bold"))
    style.configure("Big.TLabel", font=("Segoe UI", 14, "bold"))
    return style


def bg_color():
    return ttk.Style().lookup("TFrame", "background") or "SystemButtonFace"
