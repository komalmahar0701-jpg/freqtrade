"""Uses other programs the way a person does: reads their windows, clicks and types."""

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass


class ScreenError(Exception):
    pass


class UserTookMouse(ScreenError):
    pass


# Typing here would get around the question that is asked before every command.
FORBIDDEN = {
    *("cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe", "wt.exe"),
    *("regedit.exe", "mmc.exe", "taskmgr.exe", "sechealthui.exe", "consent.exe"),
    *("credentialuibroker.exe", "python.exe", "pythonw.exe", "wscript.exe", "mshta.exe"),
}
KEYS = {
    **{"enter": 0x0D, "tab": 0x09, "esc": 0x1B, "space": 0x20, "backspace": 0x08},
    **{"delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22},
    **{"left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28},
    **{"ctrl": 0x11, "shift": 0x10, "alt": 0x12},
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(code).lower(): code for code in (*range(0x30, 0x3A), *range(0x41, 0x5B))},
}
UI_AUTOMATION = ("{944DE083-8FB8-45CF-BCB7-C477ACB2F897}", 1, 0)
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2E}
UP, UNICODE = 2, 4
CONTROLS = {
    **{50000: "button", 50002: "checkbox", 50003: "list", 50004: "text box", 50005: "link"},
    **{50007: "item", 50011: "menu", 50013: "option", 50019: "tab", 50020: "text"},
    **{50024: "item", 50029: "item", 50030: "document", 50031: "button"},
}


class _Keyboard(ctypes.Structure):
    _fields_ = [
        ("key", wintypes.WORD),
        ("scan", wintypes.WORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    ]


class _Mouse(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
        ("data", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    ]


class _Either(ctypes.Union):
    _fields_ = [("keyboard", _Keyboard), ("mouse", _Mouse)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("value", _Either)]


@dataclass
class Window:
    handle: int
    title: str
    program: str


def _user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetForegroundWindow.restype = wintypes.HWND
    return user32


def _program(process: int) -> str:
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(kernel32.OpenProcess(0x1000, False, process))
    if not handle:
        return ""
    name, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
    kernel32.CloseHandle(handle)
    return name.value.rsplit("\\", 1)[-1].lower()


def windows() -> list[Window]:
    user32, found = _user32(), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(handle, _):
        title = ctypes.create_unicode_buffer(300)
        user32.GetWindowTextW(wintypes.HWND(handle), title, 300)
        hidden = wintypes.DWORD()
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute(wintypes.HWND(handle), 14, ctypes.byref(hidden), 4)
        if title.value and user32.IsWindowVisible(wintypes.HWND(handle)) and not hidden.value:
            process = wintypes.DWORD()
            user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(process))
            program = _program(process.value)
            # Without a name we cannot tell what it is (usually a program run as administrator).
            if program and program not in FORBIDDEN and title.value != "Program Manager":
                found.append(Window(handle, title.value, program))
        return True

    user32.EnumWindows(visit, 0)
    return found


def find_window(name: str) -> Window:
    everything = windows()
    for window in everything:
        if name.lower() in window.title.lower() or name.lower() in window.program:
            return window
    titles = "; ".join(window.title for window in everything)
    raise ScreenError(f"No usable window named '{name}'. Open windows: {titles or 'none'}")


def current_window() -> Window | None:
    """The window in use, unless it is this app or one that must not be operated."""
    user32 = _user32()
    handle = user32.GetForegroundWindow()
    if not handle:
        return None
    process, title = wintypes.DWORD(), ctypes.create_unicode_buffer(300)
    user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(process))
    user32.GetWindowTextW(wintypes.HWND(handle), title, 300)
    program = _program(process.value)
    if not program or program in FORBIDDEN or not title.value:
        return None
    return Window(handle, title.value, program)


def activate(window: Window) -> None:
    user32, handle = _user32(), wintypes.HWND(window.handle)
    if user32.IsIconic(handle):
        user32.ShowWindow(handle, 9)
    for _ in range(10):
        if user32.GetForegroundWindow() == window.handle:
            return
        # Windows only lets the program with the latest input switch; this key does nothing.
        _send((0xE8, 0, 0), (0xE8, 0, UP))
        user32.SetForegroundWindow(handle)
        time.sleep(0.1)
    raise ScreenError(f"Windows did not let me switch to '{window.title}'.")


def _send(*keys: tuple[int, int, int]) -> None:
    inputs = (_Input * len(keys))()
    for item, (key, scan, flags) in zip(inputs, keys, strict=True):
        item.type = 1
        item.value.keyboard = _Keyboard(key, scan, flags, 0, 0)
    sent = _user32().SendInput(len(inputs), inputs, ctypes.sizeof(_Input))
    if sent != len(keys):
        raise ScreenError("Windows blocked the typing.")


def parse_keys(keys: str) -> list[int]:
    names = keys.lower().replace("escape", "esc").replace("control", "ctrl").split("+")
    unknown = [name for name in names if name.strip() not in KEYS]
    if unknown:
        raise ScreenError(f"Unknown key: {unknown[0]}. Example: ctrl+s")
    return [KEYS[name.strip()] for name in names]


def press(window: Window, keys: str) -> None:
    codes = parse_keys(keys)
    activate(window)
    down = [(code, 0, code in EXTENDED) for code in codes]
    _send(*down, *((code, 0, flags | UP) for code, _, flags in reversed(down)))


def type_text(window: Window, text: str, cancelled) -> None:
    activate(window)
    for character in text.replace("\r", ""):
        # The user may have clicked somewhere else in the meantime.
        if cancelled() or _user32().GetForegroundWindow() != window.handle:
            raise ScreenError("Stopped: the window changed before all of the text was typed.")
        if character == "\n":  # Enter alone would send the message in chat programs
            press(window, "shift+enter")
            continue
        data = character.encode("utf-16-le")
        for i in range(0, len(data), 2):
            unit = int.from_bytes(data[i : i + 2], "little")
            _send((0, unit, UNICODE), (0, unit, UNICODE | UP))
        time.sleep(0.005)


def _mouse(flags: int, data: int = 0) -> None:
    item = _Input()
    item.value.mouse = _Mouse(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    if _user32().SendInput(1, ctypes.byref(item), ctypes.sizeof(_Input)) != 1:
        raise ScreenError("Windows blocked the mouse.")


def size() -> tuple[int, int]:
    """Of the main screen, in the pixels that the mouse uses."""
    user32 = _user32()
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def window_at(x: int, y: int) -> Window:
    """The window under this point; refuses those that must not be operated."""
    user32 = _user32()
    handle = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(x, y)), 2)
    process, title = wintypes.DWORD(), ctypes.create_unicode_buffer(300)
    user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(process))
    user32.GetWindowTextW(wintypes.HWND(handle), title, 300)
    program = _program(process.value)
    if not program or program in FORBIDDEN:
        raise ScreenError("The window at this place must not be operated by you.")
    return Window(handle, title.value, program)


def glide(x: int, y: int) -> None:
    """Moves the mouse visibly. If the user moves it too, the user wins."""
    user32, at = _user32(), wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(at))
    start, steps = (at.x, at.y), 30
    for step in range(1, steps + 1):
        part = step / steps
        part = part * part * (3 - 2 * part)  # starts and stops softly
        to = [round(a + (b - a) * part) for a, b in zip(start, (x, y), strict=True)]
        user32.SetCursorPos(*to)
        time.sleep(0.015)
        user32.GetCursorPos(ctypes.byref(at))
        if abs(at.x - to[0]) > 20 or abs(at.y - to[1]) > 20:
            raise UserTookMouse("The user moved the mouse, so I stopped.")


def use_mouse(x: int, y: int, how: str = "click") -> None:
    glide(x, y)
    down, up = (8, 16) if how == "right" else (2, 4)
    for _ in range(2 if how == "double" else 1):
        _mouse(down)
        _mouse(up)
        time.sleep(0.05)


def scroll(window: Window, direction: str) -> None:
    activate(window)
    box = wintypes.RECT()
    _user32().GetWindowRect(wintypes.HWND(window.handle), ctypes.byref(box))
    x, y = (box.left + box.right) // 2, (box.top + box.bottom) // 2
    if window_at(x, y).handle != window.handle:
        raise ScreenError("Another window covers this one.")
    glide(x, y)
    for _ in range(5):
        _mouse(0x800, 120 if direction == "up" else -120)
        time.sleep(0.05)


class Reader:
    """Windows' own accessibility interface, as used by screen readers."""

    def __init__(self, window: Window):
        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        comtypes.client.GetModule(UI_AUTOMATION)
        from comtypes.gen import UIAutomationClient as uia

        self.uia, self.window, self.gone = uia, window, comtypes.COMError
        self.client = comtypes.client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        self.root = self.client.ElementFromHandle(window.handle)

    def controls(self, limit: int = 1500) -> list[tuple[str, str, object]]:
        """(kind, name, element) for everything visible that has a name."""
        visible = self.client.CreatePropertyCondition(30022, False)
        found, result = self.root.FindAll(4, visible), []
        for i in range(min(found.Length, limit)):
            element = found.GetElement(i)
            try:
                kind = CONTROLS.get(element.CurrentControlType)
                name = " ".join((element.CurrentName or "").split())
            except self.gone:  # it disappeared in the meantime
                continue
            if kind and (name or kind == "text box"):
                result.append((kind, name[:200], element))
        return result

    def find(self, name: str, kinds: tuple[str, ...] = ()) -> tuple[str, str, object]:
        wanted = name.lower().strip()
        usable = [c for c in self.controls() if (c[0] in kinds if kinds else c[0] != "text")]
        for same in (lambda text: text == wanted, lambda text: wanted in text):
            for control in usable:
                if same(control[1].lower()):
                    return control
        names = "; ".join(f"{kind} '{text}'" for kind, text, _ in usable[:60])
        raise ScreenError(f"'{name}' is not in this window. It has: {names or 'nothing readable'}")

    def click(self, element) -> None:
        """With the mouse, so that the user can follow it; else directly."""
        activate(self.window)
        box = element.CurrentBoundingRectangle
        x, y = (box.left + box.right) // 2, (box.top + box.bottom) // 2
        if box.right > box.left and window_at(x, y).handle == self.window.handle:
            use_mouse(x, y)
            return
        for number, interface, method in (
            (10000, "IUIAutomationInvokePattern", "Invoke"),
            (10010, "IUIAutomationSelectionItemPattern", "Select"),
            (10015, "IUIAutomationTogglePattern", "Toggle"),
        ):
            pattern = element.GetCurrentPattern(number)
            if pattern:
                getattr(pattern.QueryInterface(getattr(self.uia, interface)), method)()
                return
        raise ScreenError("Another window covers this place, so I did not click.")

    def name_at(self, x: int, y: int) -> str:
        return self.client.ElementFromPoint(wintypes.POINT(x, y)).CurrentName or ""

    def check_text_box(self) -> None:
        """Typing on a button could press it, and passwords are for the user alone."""
        element = self.client.GetFocusedElement()
        if element.CurrentIsPassword:
            raise ScreenError("This is a password box. The user must type passwords themselves.")
        if CONTROLS.get(element.CurrentControlType) not in ("text box", "document", "list"):
            raise ScreenError("The cursor is not in a text box. Give the name of the box.")
