"""PC scancode mapping for VBoxManage keyboardputscancode."""

from __future__ import annotations

from ..errors import ErrorCode, VMError

MAKE = {
    "esc": "01",
    "1": "02",
    "2": "03",
    "3": "04",
    "4": "05",
    "5": "06",
    "6": "07",
    "7": "08",
    "8": "09",
    "9": "0a",
    "0": "0b",
    "minus": "0c",
    "equal": "0d",
    "bsp": "0e",
    "backspace": "0e",
    "tab": "0f",
    "q": "10",
    "w": "11",
    "e": "12",
    "r": "13",
    "t": "14",
    "y": "15",
    "u": "16",
    "i": "17",
    "o": "18",
    "p": "19",
    "lbracket": "1a",
    "rbracket": "1b",
    "enter": "1c",
    "return": "1c",
    "ctrl": "1d",
    "lctrl": "1d",
    "a": "1e",
    "s": "1f",
    "d": "20",
    "f": "21",
    "g": "22",
    "h": "23",
    "j": "24",
    "k": "25",
    "l": "26",
    "semicolon": "27",
    "apostrophe": "28",
    "grave": "29",
    "shift": "2a",
    "lshift": "2a",
    "bslash": "2b",
    "backslash": "2b",
    "z": "2c",
    "x": "2d",
    "c": "2e",
    "v": "2f",
    "b": "30",
    "n": "31",
    "m": "32",
    "comma": "33",
    "period": "34",
    "slash": "35",
    "rshift": "36",
    "alt": "38",
    "lalt": "38",
    "space": "39",
    "capslock": "3a",
    "f1": "3b",
    "f2": "3c",
    "f3": "3d",
    "f4": "3e",
    "f5": "3f",
    "f6": "40",
    "f7": "41",
    "f8": "42",
    "f9": "43",
    "f10": "44",
    "numlock": "45",
    "scrolllock": "46",
    "home": "47",
    "up": "48",
    "pgup": "49",
    "left": "4b",
    "right": "4d",
    "end": "4f",
    "down": "50",
    "pgdn": "51",
    "insert": "52",
    "delete": "53",
    "del": "53",
    "lwin": "5b",
    "super": "5b",
    "rwin": "5c",
    "apps": "5d",
    "f11": "57",
    "f12": "58",
    "pause": "e1",
}

_SHIFTED = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "_": "minus",
    "+": "equal",
    "{": "lbracket",
    "}": "rbracket",
    "|": "bslash",
    ":": "semicolon",
    '"': "apostrophe",
    "~": "grave",
    "<": "comma",
    ">": "period",
    "?": "slash",
    " ": "space",
}

_ALIASES = {
    "escape": "esc",
    "back": "bsp",
    "pageup": "pgup",
    "pagedown": "pgdn",
    "windows": "lwin",
    "win": "lwin",
    "command": "lwin",
    "cmd": "lwin",
    "option": "alt",
}

_SHIFT = "2a"
_SHIFT_BREAK = "aa"
_CTRL = "1d"
_CTRL_BREAK = "9d"
_ALT = "38"
_ALT_BREAK = "b8"


def _normalize(key: str) -> str:
    value = key.strip()
    if len(value) == 1:
        return value
    lowered = value.lower()
    return _ALIASES.get(lowered, lowered)


def _break(code: str) -> str:
    return f"{int(code, 16) | 0x80:02x}"


def key_combo_scancodes(keys: list[str]) -> list[str]:
    if not keys:
        raise VMError(ErrorCode.INVALID_ARGUMENT, "hotkey 需要至少一个按键")

    modifiers: set[str] = set()
    normal: list[str] = []
    for key in keys:
        normalized = _normalize(key)
        if normalized in {"ctrl", "lctrl"}:
            modifiers.add("ctrl")
        elif normalized in {"shift", "lshift"}:
            modifiers.add("shift")
        elif normalized in {"alt", "lalt"}:
            modifiers.add("alt")
        elif len(normalized) == 1:
            if normalized.isalpha():
                normal.append(MAKE[normalized.lower()])
                if normalized.isupper():
                    modifiers.add("shift")
            elif normalized.isdigit():
                normal.append(MAKE[normalized])
            elif normalized in _SHIFTED:
                normal.append(MAKE[_SHIFTED[normalized]])
                modifiers.add("shift")
            else:
                raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的按键: {key}")
        elif normalized in MAKE:
            normal.append(MAKE[normalized])
        else:
            raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的按键: {key}")

    if not normal:
        raise VMError(ErrorCode.INVALID_ARGUMENT, "hotkey 需要一个非修饰键")

    modifier_codes: list[str] = []
    if "ctrl" in modifiers:
        modifier_codes.append(_CTRL)
    if "shift" in modifiers:
        modifier_codes.append(_SHIFT)
    if "alt" in modifiers:
        modifier_codes.append(_ALT)

    codes: list[str] = list(modifier_codes)
    for code in normal:
        codes.append(code)
        codes.append(_break(code))
    codes.extend(_break(code) for code in reversed(modifier_codes))
    return codes


def key_scancodes(key: str) -> list[str]:
    normalized = _normalize(key)
    if normalized in MAKE:
        code = MAKE[normalized]
        return [code, _break(code)]
    if len(normalized) == 1:
        return _char_scancodes(normalized)
    raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的按键: {key}")


def key_press_parts(key: str) -> tuple[list[str], list[str]]:
    """Split scancodes into make and break parts for press-and-hold."""

    codes = key_scancodes(key)
    midpoint = len(codes) // 2
    return codes[:midpoint], codes[midpoint:]


def _char_scancodes(char: str) -> list[str]:
    if char.isalpha():
        code = MAKE[char.lower()]
        if char.isupper():
            return [_SHIFT, code, _break(code), _SHIFT_BREAK]
        return [code, _break(code)]
    if char.isdigit():
        code = MAKE[char]
        return [code, _break(code)]
    shifted = _SHIFTED.get(char)
    if shifted:
        code = MAKE[shifted]
        return [_SHIFT, code, _break(code), _SHIFT_BREAK]
    raise VMError(
        ErrorCode.UNICODE_INPUT_UNSUPPORTED,
        f"VirtualBox scancode 注入不支持字符: {char!r}",
        remediation="升级 VirtualBox 7.x 后使用 keyboardputstring，或安装 Guest Additions 使用剪贴板。",
    )
