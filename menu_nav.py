"""Turns one Joy-Con into arrow / Enter / Escape keys while the game is focused."""
import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

# Keys are sent only if the focused window's title contains this
GAME_WINDOW_TITLE = "just dance"

VK = {"a": 0x0D, "b": 0x1B, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28}
EXTENDED = {"left", "up", "right", "down"}
ULONG_PTR = wintypes.WPARAM


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _UNION(ctypes.Union):
    # Padded to the size of MOUSEINPUT, the largest member
    _fields_ = [("ki", KEYBDINPUT),
                ("_pad", ctypes.c_byte * (32 if ctypes.sizeof(ULONG_PTR) == 8 else 24))]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


def _send_key(name, key_up):
    flags = (1 if name in EXTENDED else 0) | (2 if key_up else 0)
    inp = INPUT(type=1)
    inp.ki = KEYBDINPUT(VK[name], 0, flags, 0, 0)
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        print("SendInput failed, error", ctypes.get_last_error())


def _focused_title():
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(user32.GetForegroundWindow(), buf, 256)
    return buf.value


class MenuNav:
    def __init__(self, enter=0.65, leave=0.45):
        self.enter, self.leave = enter, leave
        self.held = set()
        self.ignored_title = None

    def release_all(self):
        for name in list(self.held):
            _send_key(name, True)
        self.held.clear()

    def update(self, joycon):
        """Call about 60 times a second. Pass None if no controller is available."""
        if joycon is None:
            self.release_all()
            return

        if joycon.is_left():
            a, b = joycon.get_button_right(), joycon.get_button_down()
            x, y = joycon.get_stick_left_horizontal(), joycon.get_stick_left_vertical()
        else:
            a, b = joycon.get_button_a(), joycon.get_button_b()
            x, y = joycon.get_stick_right_horizontal(), joycon.get_stick_right_vertical()

        wanted = {name for name, on in (("a", a), ("b", b)) if on}
        for name, value in (("right", x), ("left", -x), ("up", y), ("down", -y)):
            if value > (self.leave if name in self.held else self.enter):
                wanted.add(name)

        title = _focused_title()
        if GAME_WINDOW_TITLE not in title.lower():
            if wanted and title != self.ignored_title:
                print("Input ignored, focused window is:", repr(title))
                self.ignored_title = title
            wanted = set()

        for name in self.held - wanted:
            _send_key(name, True)
        for name in wanted - self.held:
            _send_key(name, False)
        self.held = wanted
