# KlikFix is free software: you may redistribute and/or modify it under
# the GNU General Public License, version 3 or later, as published by the
# Free Software Foundation. There is NO WARRANTY. See the LICENSE file.
"""KlikFix: change how old Clickteam games start (window, full screen,
title bar, menu bar).

Play runs the game with the chosen options from a temporary copy and leaves
its files alone. Patch writes them into the game after backing it up.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import klikfix_core as core

APP_NAME = "KlikFix"
VERSION = "1.1"
BACKUP_SUFFIX = ".original"
PLAY_TAG = " [KlikFix]"
MAX_RECENT = 10
TEMP_PLAY_DIR = os.path.join(tempfile.gettempdir(), APP_NAME)


# -- Settings (%APPDATA%\KlikFix\settings.json) -----------------------------

def _settings_path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, APP_NAME, "settings.json")


def load_settings() -> dict:
    try:
        with open(_settings_path(), encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    for key in ("recent", "leftovers"):
        if not isinstance(data.get(key), list):
            data[key] = []
    if not isinstance(data.get("dpi_layers"), list):
        data["dpi_layers"] = []  # exes KlikFix set "not blurred" for
    if not isinstance(data.get("scale"), dict):
        data["scale"] = {}  # game .exe -> chosen scale (0 = off)
    return data


def save_settings(data: dict) -> None:
    path = _settings_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1)
    except OSError:
        pass  # settings are a convenience


def _is_play_copy(path: str) -> bool:
    """Only files KlikFix made for Play may ever be deleted by it."""
    name = os.path.basename(path)
    in_temp = os.path.normcase(os.path.dirname(os.path.abspath(path))) == \
        os.path.normcase(TEMP_PLAY_DIR)
    return PLAY_TAG in name or in_temp


# -- The game's window, for scaling -----------------------------------------

_user32 = ctypes.windll.user32
_user32.GetWindowLongW.restype = ctypes.c_long
_ENUM_PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def game_window(pid: int):
    """The process's largest visible top-level window that isn't a dialog."""
    found = []

    def visit(hwnd, _):
        owner = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _user32.IsWindowVisible(hwnd):
            kind = ctypes.create_unicode_buffer(64)
            _user32.GetClassNameW(hwnd, kind, 64)
            if kind.value != "#32770":  # a message box
                width, height = client_size(hwnd)
                found.append((width * height, hwnd))
        return True

    _user32.EnumWindows(_ENUM_PROC(visit), 0)
    return max(found)[1] if found else None


def client_size(hwnd) -> tuple[int, int]:
    rect = wt.RECT()
    _user32.GetClientRect(hwnd, ctypes.byref(rect))
    return rect.right, rect.bottom


def size_window(hwnd, width: int, height: int, centre_in=None) -> None:
    """Give the window exactly this client area (Windows' sums can be off)."""
    if _user32.IsIconic(hwnd) or _user32.IsZoomed(hwnd):
        return
    outer = wt.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(outer))
    for _ in range(3):
        have = client_size(hwnd)
        if have == (width, height):
            break
        frame_w = (outer.right - outer.left) - have[0]
        frame_h = (outer.bottom - outer.top) - have[1]
        left, top = outer.left, outer.top
        if centre_in:
            a_left, a_top, a_right, a_bottom = centre_in
            left = a_left + max(0, (a_right - a_left - width - frame_w) // 2)
            top = a_top + max(0, (a_bottom - a_top - height - frame_h) // 2)
        _user32.SetWindowPos(hwnd, 0, left, top, width + frame_w,
                             height + frame_h, 0x0004 | 0x0010)
        _user32.GetWindowRect(hwnd, ctypes.byref(outer))


_LAYERS_KEY = (r"Software\Microsoft\Windows NT\CurrentVersion"
               r"\AppCompatFlags\Layers")
DPI_LAYER = "HIGHDPIAWARE"


def dpi_layer(exe: str) -> bool:
    """Whether Windows is told not to blur this program at high DPI."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _LAYERS_KEY) as key:
            value, _ = winreg.QueryValueEx(key, os.path.abspath(exe))
    except OSError:
        return False
    return DPI_LAYER in str(value).split()


def set_dpi_layer(exe: str, on: bool) -> None:
    """The exe's Properties > Compatibility > "Override high DPI scaling
    behavior: Application" setting, for this user. Other settings kept."""
    import winreg
    name = os.path.abspath(exe)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _LAYERS_KEY) as key:
        try:
            value, _ = winreg.QueryValueEx(key, name)
        except FileNotFoundError:
            value = ""
        tokens = [t for t in str(value).split() if t not in ("~", DPI_LAYER)]
        if on:
            tokens.append(DPI_LAYER)
        if tokens:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ,
                              " ".join(["~"] + tokens))
        elif value:
            winreg.DeleteValue(key, name)


def _mouse_down() -> bool:
    return bool(_user32.GetAsyncKeyState(0x01) & 0x8000)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def work_rect(hwnd=None) -> tuple[int, int, int, int]:
    """The usable area (no taskbar) of the monitor showing ``hwnd``, or of
    the main monitor: left, top, right, bottom."""
    user32 = ctypes.windll.user32
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    monitor = user32.MonitorFromWindow(hwnd, 2) if hwnd else None
    if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        r = info.rcWork
        return r.left, r.top, r.right, r.bottom
    rect = wt.RECT()
    if user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, 1920, 1040


class _DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", wt.WCHAR * 32), ("dmSpecVersion", wt.WORD),
                ("dmDriverVersion", wt.WORD), ("dmSize", wt.WORD),
                ("dmDriverExtra", wt.WORD), ("dmFields", wt.DWORD),
                ("dmPosition", ctypes.c_long * 2),
                ("dmDisplayOrientation", wt.DWORD),
                ("dmDisplayFixedOutput", wt.DWORD), ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short),
                ("dmFormName", wt.WCHAR * 32), ("dmLogPixels", wt.WORD),
                ("dmBitsPerPel", wt.DWORD), ("dmPelsWidth", wt.DWORD),
                ("dmPelsHeight", wt.DWORD), ("dmDisplayFlags", wt.DWORD),
                ("dmDisplayFrequency", wt.DWORD), ("dmICMMethod", wt.DWORD),
                ("dmICMIntent", wt.DWORD), ("dmMediaType", wt.DWORD),
                ("dmDitherType", wt.DWORD), ("dmReserved1", wt.DWORD),
                ("dmReserved2", wt.DWORD), ("dmPanningWidth", wt.DWORD),
                ("dmPanningHeight", wt.DWORD)]


def display_mode() -> tuple[int, int, int] | None:
    mode = _DEVMODEW()
    mode.dmSize = ctypes.sizeof(_DEVMODEW)
    if not ctypes.windll.user32.EnumDisplaySettingsW(None, -1,  # current
                                                     ctypes.byref(mode)):
        return None
    return mode.dmPelsWidth, mode.dmPelsHeight, mode.dmBitsPerPel


def restore_display_mode() -> None:
    """Back to the mode saved in the registry (the user's own)."""
    ctypes.windll.user32.ChangeDisplaySettingsW(None, 0)


# -- Drag and drop from Explorer (WM_DROPFILES) -----------------------------

WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4
_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


def enable_drop(root: tk.Tk, on_files) -> None:
    user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
    user32.GetParent.restype = wt.HWND
    user32.GetParent.argtypes = [wt.HWND]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.CallWindowProcW.restype = _LRESULT
    user32.CallWindowProcW.argtypes = [
        ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    shell32.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]
    shell32.DragFinish.argtypes = [wt.HANDLE]
    shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]

    root.update_idletasks()
    hwnd = user32.GetParent(root.winfo_id())
    dropped: list[list[str]] = []
    old = None

    def poll():
        while dropped:
            on_files(dropped.pop(0))
        root.after(150, poll)

    def proc(window, message, wparam, lparam):
        if message == WM_DROPFILES:
            names = []
            for index in range(shell32.DragQueryFileW(wparam, 0xFFFFFFFF,
                                                      None, 0)):
                size = shell32.DragQueryFileW(wparam, index, None, 0) + 1
                buffer = ctypes.create_unicode_buffer(size)
                shell32.DragQueryFileW(wparam, index, buffer, size)
                names.append(buffer.value)
            shell32.DragFinish(wparam)
            # Queue only: calling tkinter from here re-enters Tcl and crashes.
            dropped.append(names)
            return 0
        return user32.CallWindowProcW(old, window, message, wparam, lparam)

    callback = _WNDPROC(proc)
    root._drop_callback = callback  # must outlive the window
    old = user32.SetWindowLongPtrW(
        hwnd, GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p).value)
    shell32.DragAcceptFiles(hwnd, True)
    poll()


def _short(text: str, limit: int = 52) -> str:
    """Shorten a long path in the middle."""
    if len(text) <= limit:
        return text
    keep = (limit - 1) // 2
    return text[:keep] + "…" + text[-keep:]


def _resource(name: str) -> str:
    """A file beside the script, or inside the one-file build."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


# -- The window -------------------------------------------------------------

class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.game: core.Game | None = None
        self.locked = False
        self.base_size = None
        self.original: dict = {}
        self.running = None      # the game Play started, while it runs
        self.forced_from = None  # the player's choices while scaling forces
        self.area = (0, 0, 1920, 1040)
        self._clean_leftovers()

        root.title(f"{APP_NAME} {VERSION}")
        try:
            root.iconbitmap(default=_resource("icon.ico"))
        except tk.TclError:
            pass
        root.resizable(False, False)
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        base = ("Segoe UI", 10)
        style.configure(".", font=base)
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 12))
        style.configure("Hint.TLabel", foreground="#5f6368")
        style.configure("Big.TButton", font=("Segoe UI Semibold", 11),
                        padding=(18, 6))

        outer = ttk.Frame(root, padding=16)
        outer.grid(sticky="nsew")

        # Drop zone
        self.zone = tk.Canvas(outer, width=440, height=96, highlightthickness=0,
                              background="#f3f6fb", cursor="hand2")
        self.zone.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.zone.create_rectangle(3, 3, 437, 93, dash=(6, 4),
                                   outline="#8aa4c8", width=2)
        self.zone_text = self.zone.create_text(
            220, 36, text="Drop a game here", font=("Segoe UI Semibold", 12),
            fill="#2b4a73")
        self.zone.create_text(
            220, 64, text="or click to choose one", font=base, fill="#5f6368")
        self.zone.bind("<Button-1>", lambda _e: self.choose())

        buttons = ttk.Frame(outer)
        buttons.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(buttons, text="Browse…", command=self.choose).pack(
            side="left")
        self.recent_button = ttk.Menubutton(buttons, text="Recent games")
        self.recent_menu = tk.Menu(self.recent_button, tearoff=False,
                                   postcommand=self._fill_recent)
        self.recent_button["menu"] = self.recent_menu
        self.recent_button.pack(side="right")

        # Game
        self.name_label = ttk.Label(outer, text="No game chosen yet",
                                    style="Title.TLabel")
        self.name_label.grid(row=2, column=0, columnspan=2, sticky="w",
                             pady=(16, 0))
        self.info_label = ttk.Label(outer, text="", style="Hint.TLabel",
                                    wraplength=440)
        self.info_label.grid(row=3, column=0, columnspan=2, sticky="w")

        # Options
        box = ttk.LabelFrame(outer, text=" How the game starts ", padding=10)
        box.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.vars: dict[str, tk.BooleanVar] = {}
        self.widgets: list[ttk.Widget] = []

        self.mode = tk.StringVar(value="window")
        self.mode_radios: list[ttk.Widget] = []
        row = ttk.Frame(box)
        row.pack(anchor="w")
        for value, text in (("window", "In a window"),
                            ("fullscreen", "Full screen")):
            radio = ttk.Radiobutton(row, text=text, value=value,
                                    variable=self.mode, command=self._changed)
            radio.pack(side="left", padx=(0, 18))
            self.widgets.append(radio)
            self.mode_radios.append(radio)

        self.resolution_check = self._check(
            box, "resolution", "Change the screen resolution in full screen",
            indent=True)
        ttk.Separator(box).pack(fill="x", pady=8)
        self._check(box, "titlebar", "Show the title bar")
        self._check(box, "menubar", "Show the menu bar")
        self.switch_check = self._check(
            box, "switch", "Let players switch between window and full screen")
        self.stretch_check = self._check(
            box, "stretch", "Stretch the game to fill the window")

        # Scaling: whole-number sizes only, so every pixel stays square.
        scale_box = ttk.LabelFrame(outer, text=" Make it bigger ", padding=10)
        scale_box.grid(row=4, column=0, columnspan=2, sticky="ew",
                       pady=(12, 0))
        self.scale_on = tk.BooleanVar(value=False)
        scale_row = ttk.Frame(scale_box)
        scale_row.pack(anchor="w", fill="x")
        self.scale_check = ttk.Checkbutton(
            scale_row, text="Scale up with sharp pixels", variable=self.scale_on,
            command=self._scale_changed)
        self.scale_check.pack(side="left")
        self.scale_pick = ttk.Combobox(scale_row, state="readonly", width=20)
        self.scale_pick.pack(side="right")
        self.scale_pick.bind("<<ComboboxSelected>>",
                             lambda _e: self._scale_changed())
        self.scale_hint = ttk.Label(scale_box, style="Hint.TLabel",
                                    wraplength=420, justify="left", text="")
        self.scale_hint.pack(anchor="w", pady=(4, 0))
        self.scales: list[int] = []

        status_row = ttk.Frame(outer)
        status_row.grid(row=6, column=0, columnspan=2, sticky="ew",
                        pady=(10, 0))
        self.status = ttk.Label(status_row, text="", style="Hint.TLabel")
        self.status.pack(side="left")
        self.reset_button = ttk.Button(status_row, text="Undo my changes",
                                       command=self.reset)
        self.reset_button.pack(side="right")

        # Actions: Patch sits far from Play so it isn't hit by mistake.
        actions = ttk.Frame(outer)
        actions.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.play_button = ttk.Button(actions, text="▶  Play",
                                      style="Big.TButton", command=self.play)
        self.play_button.pack(side="left")
        self.patch_button = ttk.Button(actions, text="Patch…",
                                       command=self.patch)
        self.patch_button.pack(side="right")

        self.restore_button = ttk.Button(
            outer, text="Restore the original", command=self.restore)
        self.restore_button.grid(row=8, column=0, columnspan=2, sticky="w",
                                 pady=(10, 0))
        self.restore_button.grid_remove()

        ttk.Label(outer, style="Hint.TLabel", wraplength=440, justify="left",
                  text="Play runs the game with these options and leaves its "
                       "files alone.  Patch saves them into the game itself "
                       "and keeps a copy of the original.").grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(12, 0))

        self._set_enabled(False)
        try:
            enable_drop(root, self.dropped)
        except Exception:  # noqa: BLE001 -- drag and drop is optional
            self.zone.itemconfigure(self.zone_text, text="Choose a game")

    # -- widgets and state ------------------------------------------------

    def _check(self, parent, key: str, text: str, indent: bool = False):
        var = tk.BooleanVar(value=False)
        self.vars[key] = var
        check = ttk.Checkbutton(parent, text=text, variable=var,
                                command=self._changed)
        check.pack(anchor="w", padx=(24 if indent else 0, 0), pady=2)
        self.widgets.append(check)
        return check

    def _set_enabled(self, on: bool) -> None:
        state = "!disabled" if on else "disabled"
        for widget in self.widgets + [self.play_button, self.patch_button,
                                      self.reset_button, self.scale_check,
                                      self.scale_pick]:
            widget.state([state])
        self._refresh_play()
        if on:
            self._changed()

    def _refresh_play(self) -> None:
        if self.running is not None:
            self.play_button.configure(text="Playing…")
            self.play_button.state(["disabled"])
        else:
            self.play_button.configure(text="▶  Play")
            self.play_button.state(["!disabled" if self.game
                                    else "disabled"])

    # -- scaling ----------------------------------------------------------

    def _base_size(self):
        """The game's own size: Patch may have saved a scaled one."""
        backup = self._backup_path()
        if os.path.isfile(backup):
            try:
                return core.load(backup).size or self.game.size
            except Exception:  # noqa: BLE001 -- a damaged backup
                pass
        return self.game.size

    def _installed_scale(self) -> int:
        """The scale Patch saved into this game, or 0."""
        base, size = self.base_size, self.game.size
        if not base or not size or size == base or \
                not self.original.get("stretch"):
            return 0
        if size[0] % base[0] or size[0] // base[0] * base[1] != size[1]:
            return 0
        return size[0] // base[0]

    def _fill_scales(self) -> None:
        self.base_size = self._base_size()
        size = self.base_size
        why = None
        if not size:
            why = "KlikFix couldn't read this game's window size."
        elif not self.game.exe:
            why = "Choose the game's .exe to use scaling."
        elif self.locked and (self.original["fullscreen"]
                              or not self.original["stretch"]):
            why = ("This game checks its own files in a way KlikFix can't "
                   "update, and it wasn't made with stretching on, so it "
                   "can't be scaled.")
        if why:
            self.scales = []
            self.scale_on.set(False)
            self.scale_pick.configure(values=[])
            self.scale_pick.set("")
            self.scale_hint.configure(text=why)
            return
        width, height = size
        self.area = work_rect(self._window())
        left, top_edge, right, bottom = self.area
        top = core.max_scale(size, (right - left, bottom - top_edge))
        self.scales = list(range(top, 0, -1))
        self.scale_pick.configure(values=[
            f"{n}×   ({width * n} × {height * n})" for n in self.scales])
        installed = self._installed_scale()
        remembered = self.settings["scale"].get(os.path.normcase(
            self.game.exe), 0)
        chosen = installed or remembered
        self.scale_on.set(bool(chosen))
        self.scale_pick.current(self.scales.index(min(chosen or top, top)))
        self.scale_hint.configure(
            text="Plays in a window at a whole-number size, so every pixel "
                 "stays sharp and square.")

    def _window(self):
        """KlikFix's own top-level window."""
        return _user32.GetAncestor(self.root.winfo_id(), 2)  # GA_ROOT

    def _scale(self) -> int:
        if not self.scale_on.get() or not self.scales:
            return 0
        index = self.scale_pick.current()
        return self.scales[index] if index >= 0 else self.scales[0]

    def _scale_changed(self) -> None:
        if self.game and self.game.exe and self.scales:
            self.settings["scale"][os.path.normcase(self.game.exe)] = \
                self._scale()
            save_settings(self.settings)
        self._changed()

    def _choices(self) -> dict:
        choices = {key: var.get() for key, var in self.vars.items()}
        choices["fullscreen"] = self.mode.get() == "fullscreen"
        return choices

    def _show(self, options: dict) -> None:
        self.mode.set("fullscreen" if options["fullscreen"] else "window")
        for key, var in self.vars.items():
            var.set(options[key])

    def _changes(self) -> dict:
        """Only the options the user changed."""
        return {key: value for key, value in self._choices().items()
                if value != self.original.get(key)}

    def _force_shown(self, scaling: bool) -> None:
        """While scaling, show the options it sets; give the player's own
        choices back when it's turned off."""
        forced = {"stretch": True, "switch": False, "resolution": False}
        if scaling and self.forced_from is None:
            self.forced_from = (self.mode.get(), {
                key: self.vars[key].get() for key in forced})
            self.mode.set("window")
            for key, value in forced.items():
                self.vars[key].set(value)
        elif not scaling and self.forced_from is not None:
            mode, saved = self.forced_from
            self.forced_from = None
            self.mode.set(mode)
            for key, value in saved.items():
                self.vars[key].set(value)

    def _describe(self, data: bytes | None) -> str:
        scale = self._scale()
        if scale and self.base_size:
            width, height = self.base_size
            size = f"{scale}×  ({width * scale} × {height * scale})"
            if data == self.game.data:
                return f"Plays at {size}, as saved in the game."
            return f"Will play at {size}."
        if data == self.game.data:
            return "These are the game's own options."
        return "You've changed some options."

    def _changed(self) -> None:
        if not self.game:
            return
        scaling = bool(self._scale())
        self._force_shown(scaling)
        self.scale_check.state(["!disabled" if self.scales else "disabled"])
        self.scale_pick.state(["!disabled" if self.scales else "disabled"])
        # Scaling sets these itself; a locked game can't be changed at all.
        for widget in self.widgets:
            off = self.locked or (scaling and (
                widget in self.mode_radios
                or widget in (self.switch_check, self.stretch_check)))
            widget.state(["disabled" if off else "!disabled"])
        full = self.mode.get() == "fullscreen"
        if not full or scaling or self.locked:
            self.resolution_check.state(["disabled"])
        if not full:
            self.vars["resolution"].set(False)  # it would force full screen
        if self.locked:
            self._status("This game won't start if its options are changed.")
            self.patch_button.state(["disabled"])
            self.reset_button.state(["disabled"])
            return
        data = self._patched_data(quiet=True)
        self._status(self._describe(data))
        changed = data != self.game.data
        self.patch_button.state(["!disabled" if changed else "disabled"])
        self.reset_button.state(["!disabled" if changed else "disabled"])

    def _status(self, text: str) -> None:
        self.status.configure(text=text)

    # -- choosing a game --------------------------------------------------

    def choose(self) -> None:
        initial = None
        if self.settings["recent"]:
            initial = os.path.dirname(self.settings["recent"][0])
        path = filedialog.askopenfilename(
            parent=self.root, title="Choose a game", initialdir=initial,
            filetypes=[("Games", "*.exe;*.gam;*.cca"), ("All files", "*.*")])
        if path:
            self.open(os.path.normpath(path))

    def dropped(self, names: list[str]) -> None:
        if names:
            self.open(names[0])

    def _fill_recent(self) -> None:
        menu = self.recent_menu
        menu.delete(0, "end")
        recent = [p for p in self.settings["recent"]
                  if isinstance(p, str) and os.path.isfile(p)]
        if not recent:
            menu.add_command(label="(nothing yet)", state="disabled")
            return
        for path in recent:
            menu.add_command(
                label=f"{os.path.basename(path)}   —   {os.path.dirname(path)}",
                command=lambda p=path: self.open(p))
        menu.add_separator()
        menu.add_command(label="Clear this list", command=self._clear_recent)

    def _clear_recent(self) -> None:
        self.settings["recent"] = []
        save_settings(self.settings)

    def _remember(self, path: str) -> None:
        recent = [p for p in self.settings["recent"]
                  if os.path.normcase(str(p)) != os.path.normcase(path)]
        self.settings["recent"] = [path] + recent[:MAX_RECENT - 1]
        save_settings(self.settings)

    def open(self, path: str) -> None:
        try:
            game = core.load(path)
        except core.NotAGame as error:
            messagebox.showwarning(APP_NAME, f"{os.path.basename(path)}\n\n"
                                   f"{error}", parent=self.root)
            return
        except OSError as error:
            messagebox.showerror(APP_NAME, "Couldn't open that file.\n\n"
                                 f"{error.strerror or error}", parent=self.root)
            return
        except Exception:  # noqa: BLE001 -- any malformed file
            messagebox.showwarning(APP_NAME, f"{os.path.basename(path)}\n\n"
                                   "Couldn't read this game.", parent=self.root)
            return
        self.game = game
        self.forced_from = None
        self.locked = core.locked(game)
        self.original = core.read_options(game.flags)
        self._show(self.original)
        self.name_label.configure(text=game.title or os.path.basename(path))
        size = self._base_size()
        size_text = f"{size[0]} × {size[1]}  ·  " if size else ""
        self.info_label.configure(
            text=f"{game.product_name}  ·  {size_text}"
                 f"{os.path.basename(game.exe or path)}  ·  "
                 f"{_short(os.path.dirname(path), 40)}")
        self.patch_button.configure(text="Patch…")
        self.restore_button.configure(text="Restore the original")
        self.zone.itemconfigure(self.zone_text, text="Drop another game here")
        self._remember(path)
        self._fill_scales()
        self._set_enabled(True)
        self._refresh_restore()

    def _backup_path(self) -> str:
        return self.game.path + BACKUP_SUFFIX

    def _refresh_restore(self) -> None:
        if self.game and os.path.isfile(self._backup_path()):
            self.restore_button.grid()
        else:
            self.restore_button.grid_remove()

    def reset(self) -> None:
        if self.game:
            self.forced_from = None
            self._show(self.original)
            installed = self._installed_scale()
            self.scale_on.set(bool(installed))
            if installed and installed in self.scales:
                self.scale_pick.current(self.scales.index(installed))
            self._scale_changed()

    def _patched_data(self, quiet: bool = False) -> bytes | None:
        """The options file as it would be with these choices."""
        try:
            flags = core.apply_options(self.game.flags, self._changes())
            size = None
            if self.base_size:
                # Patch saves the scaled size, so the game opens at it.
                scale = self._scale()
                size = self.base_size
                if scale:
                    size = (size[0] * scale, size[1] * scale)
            if self._scale():
                flags = core.scaled_flags(flags)
            if flags == self.game.flags and size in (None, self.game.size):
                return self.game.data
            return core.with_flags(self.game, flags, size)
        except Exception as error:  # noqa: BLE001
            if not quiet:
                messagebox.showerror(APP_NAME, "Couldn't apply the options."
                                     f"\n\n{error}", parent=self.root)
            return None

    # -- Play -------------------------------------------------------------

    def play(self) -> None:
        if self.running is not None:
            return
        game = self.game
        if not game.exe:
            messagebox.showinfo(
                APP_NAME, "There's no game program (.exe) beside this file to "
                "run.  Choose the game's .exe instead, or use Patch.",
                parent=self.root)
            return
        folder = os.path.dirname(game.exe)
        patched = self._patched_data()
        if patched is None:
            return
        if patched == game.data:
            self._launch(game.exe, folder, [])
            return
        # Copy the runtime, plus the data file for a 1996 game. A 1996
        # runtime finds its data by its own name, so both copies share it.
        try:
            files = dict(self._files_for(patched))
        except ValueError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self.root)
            return
        sources = [(game.exe, files.get(game.exe))]
        if game.path != game.exe:
            sources.append((game.path, patched))
        stem = os.path.splitext(os.path.basename(game.exe))[0]
        # Prefer the game's folder, so it finds its files and saves where it
        # always does; fall back to a temp folder if that is read-only.
        for place, name in ((folder, stem + PLAY_TAG), (TEMP_PLAY_DIR, stem)):
            copies = []
            try:
                os.makedirs(place, exist_ok=True)
                for source, data in sources:
                    copy = os.path.join(place, name
                                        + os.path.splitext(source)[1])
                    self._delete_copy(copy)
                    copies.append(copy)
                    self.settings["leftovers"].append(copy)
                    if data is None:
                        shutil.copyfile(source, copy)
                    else:
                        with open(copy, "wb") as handle:
                            handle.write(data)
            except OSError:
                for copy in copies:
                    self._delete_copy(copy)
                continue
            save_settings(self.settings)
            self._launch(copies[0], folder, copies)
            return
        messagebox.showerror(APP_NAME, "Couldn't prepare the game to play.",
                             parent=self.root)

    def _launch(self, exe: str, folder: str, cleanup: list[str]) -> None:
        before = display_mode()
        scale = self._scale()
        env = None
        if scale:
            # Without this, Windows blurs the game when the display is set
            # above 100%, undoing the sharp scaling.
            env = dict(os.environ)
            layers = env.get("__COMPAT_LAYER", "")
            env["__COMPAT_LAYER"] = (layers + " HighDpiAware").strip()
        try:
            process = subprocess.Popen([exe], cwd=folder, env=env)
        except OSError as error:
            messagebox.showerror(APP_NAME, "Couldn't start the game.\n\n"
                                 f"{error.strerror or error}", parent=self.root)
            for copy in cleanup:
                self._delete_copy(copy)
            return
        self.running = process
        self._refresh_play()
        self._status("The game is running.")
        size = self.base_size if scale else None
        top = self.scales[0] if self.scales else 1
        self._watch(process, cleanup, before, size, scale, top, None)

    def _watch(self, process, copies: list[str], before, size, scale: int,
               top: int, hwnd) -> None:
        """Polled from Tk's loop (tkinter isn't thread-safe)."""
        if process.poll() is None:
            if size:
                hwnd = self._keep_scaled(process.pid, size, scale, top, hwnd)
            self.root.after(250, self._watch, process, copies, before, size,
                            scale, top, hwnd)
            return
        # A game that changed the resolution and didn't change it back.
        if before and display_mode() not in (None, before):
            restore_display_mode()
        if self.running is process:
            self.running = None
            self._refresh_play()
        self._status("The game has closed.")
        for copy in copies:
            self.root.after(1500, self._delete_copy, copy)

    def _keep_scaled(self, pid: int, size, scale: int, top: int, hwnd):
        """Size the game's window to a whole multiple, and keep it there."""
        first = hwnd is None
        if first or not _user32.IsWindow(hwnd):
            hwnd = game_window(pid)
            if not hwnd:
                return None
            first = True
        if _mouse_down() or _user32.IsIconic(hwnd) or _user32.IsZoomed(hwnd):
            return hwnd  # let a drag finish; maximised is the player's call
        width, height = client_size(hwnd)
        if not first:
            # Keep a whole multiple the player chose; snap anything else.
            fits = width % size[0] == 0 and \
                width // size[0] * size[1] == height
            if fits:
                return hwnd
            scale = min(top, max(1, round(width / size[0])))
        size_window(hwnd, size[0] * scale, size[1] * scale,
                    self.area if first else None)
        return hwnd

    def _delete_copy(self, copy: str) -> None:
        if not isinstance(copy, str) or not _is_play_copy(copy):
            return
        try:
            os.remove(copy)
        except FileNotFoundError:
            pass
        except OSError:
            return  # still in use; retried next start
        if copy in self.settings["leftovers"]:
            self.settings["leftovers"].remove(copy)
            save_settings(self.settings)

    def _clean_leftovers(self) -> None:
        for copy in list(self.settings["leftovers"]):
            if isinstance(copy, str) and _is_play_copy(copy):
                self._delete_copy(copy)
            else:
                self.settings["leftovers"].remove(copy)

    # -- Patch ------------------------------------------------------------

    def _files_for(self, data: bytes) -> list[tuple[str, bytes]]:
        """Each file Patch writes: the options file, and for a 1996 game
        whose runtime checks it, the .exe with its checks updated."""
        files = [(self.game.path, data)]
        runtime = core.runtime_for(self.game, data)
        if runtime is not None:
            files.append((self.game.exe, runtime))
        return files

    def patch(self) -> None:
        game = self.game
        data = self._patched_data()
        if data is None:
            return
        try:
            files = self._files_for(data)
        except ValueError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self.root)
            return
        names = " and ".join(os.path.basename(p) for p, _ in files)
        have_backup = all(os.path.isfile(p + BACKUP_SUFFIX) for p, _ in files)
        note = ("The originals are already saved beside them." if have_backup
                and len(files) > 1 else "The original is already saved "
                "beside it." if have_backup else "The original"
                + ("s are" if len(files) > 1 else " is") + " saved beside "
                f"{'them' if len(files) > 1 else 'it'} as <file>"
                f"{BACKUP_SUFFIX}.")
        if not messagebox.askokcancel(
                APP_NAME, f"Save these options into {names}?\n\n{note}",
                parent=self.root):
            return
        temps = []
        try:
            for path, new in files:
                temp = path + ".klikfix-tmp"
                temps.append(temp)
                with open(temp, "wb") as handle:
                    handle.write(new)
            for path, _ in files:
                if not os.path.isfile(path + BACKUP_SUFFIX):
                    shutil.copy2(path, path + BACKUP_SUFFIX)
            for (path, _), temp in zip(files, temps, strict=True):
                os.replace(temp, path)
        except OSError as error:
            for temp in temps:
                try:
                    os.remove(temp)
                except OSError:
                    pass
            if isinstance(error, PermissionError) and len(files) == 1:
                self._offer_copy(data)
            else:
                messagebox.showerror(
                    APP_NAME, f"Couldn't change {names}.\n\n"
                    f"{error.strerror or error}\n\nIf the game is running, "
                    "close it and try again.  If it's inside Program "
                    "Files, copy the game's folder somewhere else first.",
                    parent=self.root)
            return
        self._set_sharp(game.exe or game.path, bool(self._scale()))
        self.open(game.path)
        self._status(f"Saved into {names}.")

    def _set_sharp(self, exe: str, on: bool) -> None:
        """Ask Windows not to blur a scaled game launched on its own.
        Only a setting KlikFix added is ever taken away again."""
        ours = self.settings["dpi_layers"]
        key = os.path.normcase(os.path.abspath(exe))
        try:
            if on and not dpi_layer(exe):
                set_dpi_layer(exe, True)
                ours.append(key)
            elif not on and key in ours:
                set_dpi_layer(exe, False)
            if not on and key in ours:
                ours.remove(key)
        except OSError:
            return  # a convenience; Play still scales sharply
        save_settings(self.settings)

    def _offer_copy(self, data: bytes) -> None:
        name = os.path.basename(self.game.path)
        extension = os.path.splitext(name)[1] or ".exe"
        if not messagebox.askyesno(
                APP_NAME, f"Windows won't let KlikFix change {name} where it "
                "is (for example, inside Program Files).\n\nSave a patched "
                "copy somewhere else instead?", parent=self.root):
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Save a patched copy", initialfile=name,
            defaultextension=extension,
            filetypes=[("Game files", f"*{extension}")])
        if not path:
            return
        try:
            with open(path, "wb") as handle:
                handle.write(data)
        except OSError as error:
            messagebox.showerror(APP_NAME, "Couldn't save the copy.\n\n"
                                 f"{error.strerror or error}", parent=self.root)
            return
        self._set_sharp(path, bool(self._scale()))
        messagebox.showinfo(
            APP_NAME, "Saved. If the game needs files from its own folder, "
            "put the copy in that folder too.", parent=self.root)

    def restore(self) -> None:
        game = self.game
        name = os.path.basename(game.path)
        if not messagebox.askokcancel(
                APP_NAME, f"Put the original {name} back?\n\nAny options "
                "saved with Patch will be undone.", parent=self.root):
            return
        paths = [game.path]
        if game.exe and game.exe != game.path and \
                os.path.isfile(game.exe + BACKUP_SUFFIX):
            paths.append(game.exe)  # a 1996 runtime whose checks Patch set
        try:
            for path in paths:
                os.replace(path + BACKUP_SUFFIX, path)
            self._set_sharp(game.exe or game.path, False)
        except OSError as error:
            messagebox.showerror(
                APP_NAME, f"Couldn't restore {name}.\n\n"
                f"{error.strerror or error}\n\nIf the game is running, "
                "close it and try again.", parent=self.root)
            return
        self.open(game.path)
        self._status(f"The original {name} is back.")


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    app = App(root)
    for arg in sys.argv[1:]:
        if os.path.isfile(arg):
            app.open(os.path.abspath(arg))
            break
    root.mainloop()


if __name__ == "__main__":
    main()
