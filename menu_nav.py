import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0

VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28

EXTENDED_VKS = {VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN}

is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8
ULONG_PTR = ctypes.c_ulonglong if is_64bit else ctypes.c_ulong


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", KEYBDINPUT),
        # Pad union to match MOUSEINPUT (largest member in Win32 INPUT)
        ("_pad", ctypes.c_byte * (32 if is_64bit else 24)),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_input", _INPUT_UNION),
    ]


EXPECTED_INPUT_SIZE = 40 if is_64bit else 28
assert ctypes.sizeof(INPUT) == EXPECTED_INPUT_SIZE, (
    f"Unexpected sizeof(INPUT)={ctypes.sizeof(INPUT)}, expected {EXPECTED_INPUT_SIZE}"
)

LPINPUT = ctypes.POINTER(INPUT)
user32.SendInput.argtypes = [wintypes.UINT, LPINPUT, ctypes.c_int]
user32.SendInput.restype = wintypes.UINT


# def _send_key(vk: int, key_up: bool = False):
#     scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
#     flags = KEYEVENTF_SCANCODE
#     if vk in EXTENDED_VKS:
#         flags |= KEYEVENTF_EXTENDEDKEY
#     if key_up:
#         flags |= KEYEVENTF_KEYUP
#
#     inp = INPUT()
#     inp.type = INPUT_KEYBOARD
#     inp.ki = KEYBDINPUT(
#         wVk=0,
#         wScan=scan,
#         dwFlags=flags,
#         time=0,
#         dwExtraInfo=0,
#     )
#     sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
#     if sent != 1:
#         print(f"[menu_nav] SendInput returned {sent}, last_error={ctypes.get_last_error()}")
def _send_key(vk: int, key_up: bool = False):
    flags = 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP

    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(
        wVk=vk,
        wScan=0,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if sent != 1:
        print(f"[menu_nav] SendInput returned {sent}, last_error={ctypes.get_last_error()}")


def attach_menu_nav_hook(joycon, deadzone_enter: float = 0.65, deadzone_exit: float = 0.45):
    state = {
        "a": False,
        "b": False,
        "left": False,
        "right": False,
        "up": False,
        "down": False,
    }
    debug_counter = 0

    def _update_key(key_name: str, active: bool, vk: int):
        was_active = state[key_name]
        if active and not was_active:
            print(f"[menu_nav] DOWN {key_name} (vk=0x{vk:02X})")
            _send_key(vk, key_up=False)
            state[key_name] = True
        elif not active and was_active:
            print(f"[menu_nav] UP   {key_name} (vk=0x{vk:02X})")
            _send_key(vk, key_up=True)
            state[key_name] = False

    def on_report(jc):
        nonlocal debug_counter
        a_val = bool(jc.get_button_a())
        b_val = bool(jc.get_button_b())

        if jc.is_right():
            sx = jc.get_stick_right_horizontal()
            sy = jc.get_stick_right_vertical()
        else:
            sx = jc.get_stick_left_horizontal()
            sy = jc.get_stick_left_vertical()

        debug_counter += 1
        if debug_counter % 120 == 0:
            print(f"[menu_nav] alive | A={a_val} B={b_val} sx={sx:.2f} sy={sy:.2f}")

        _update_key("a", a_val, VK_RETURN)
        _update_key("b", b_val, VK_ESCAPE)

        def _axis_dir(val: float, pos_name: str, neg_name: str):
            pos_active = val > deadzone_enter or (state[pos_name] and val > deadzone_exit)
            neg_active = val < -deadzone_enter or (state[neg_name] and val < -deadzone_exit)
            return pos_active, neg_active

        right_on, left_on = _axis_dir(sx, "right", "left")
        up_on, down_on = _axis_dir(sy, "up", "down")

        _update_key("left", left_on, VK_LEFT)
        _update_key("right", right_on, VK_RIGHT)
        _update_key("up", up_on, VK_UP)
        _update_key("down", down_on, VK_DOWN)

    joycon.register_update_hook(on_report)