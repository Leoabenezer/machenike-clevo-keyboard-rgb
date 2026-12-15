"""Portable Keyboard RGB controller and animator for Machenike / Clevo laptops.

Uses only InsydeDCHU.dll SetDCHU_Data command 103 (SetKBLED) to control the
keyboard backlight (Clevo 0xF0/0xF1/0xF2 color channels, 0xF4 brightness, and
0xE0 RGB mode) and read-only GetDCHU_Data_Buffer(13) for hardware inspection,
without touching touchpad, fan, or other ACPI controls.
"""

from __future__ import annotations

import argparse
import colorsys
import ctypes
import json
import math
import os
import subprocess
import sys
import time
import winreg
from pathlib import Path
from typing import Callable

CONFIG_PATH = Path(__file__).with_name("keyboard_rgb_config.json")

CMD_KB_TYPE = 13
CMD_SET_KBLED = 103
SUBCMD_ZONE_LEFT = 0xF0
SUBCMD_ZONE_MID = 0xF1
SUBCMD_ZONE_RIGHT = 0xF2
SUBCMD_BRIGHTNESS = 0xF4
SUBCMD_MODE = 0xE0

ZONE_SUBCMDS = (SUBCMD_ZONE_LEFT, SUBCMD_ZONE_MID, SUBCMD_ZONE_RIGHT)
MAX_HW_BRIGHTNESS = 191  # Clevo EC max brightness step (0xBF)
DEFAULT_COLOR_HEX = "#00FF23"

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "MachenikeKeyboardRGB"

DAEMON_MUTEX_NAME = "Local\\MachenikeKeyboardRGB_DaemonMutex"
GUI_MUTEX_NAME = "Local\\MachenikeKeyboardRGB_GuiMutex"
DAEMON_STOP_EVENT_NAME = "Local\\MachenikeKeyboardRGB_StopEvent"

ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0
EVENT_MODIFY_STATE = 0x0002
SYNCHRONIZE = 0x00100000

ColorRGB = tuple[int, int, int]
SeqColors = tuple[ColorRGB, ColorRGB, ColorRGB]
EffectFn = Callable[[float, float, ColorRGB, SeqColors], ColorRGB]

STANDARD_DCHU_CANDIDATES = (
    r"C:\Program Files (x86)\ControlCenter\DCHU\InsydeDCHU.dll",
    r"C:\Program Files\ControlCenter\DCHU\InsydeDCHU.dll",
    r"C:\Program Files (x86)\ControlCenter\InsydeDCHU.dll",
    r"C:\Program Files\ControlCenter\InsydeDCHU.dll",
    r"C:\Program Files (x86)\Clevo Control Center\DCHU\InsydeDCHU.dll",
    r"C:\Program Files\Clevo Control Center\DCHU\InsydeDCHU.dll",
    r"C:\Program Files (x86)\OEM\ControlCenter\DCHU\InsydeDCHU.dll",
    r"C:\Program Files\OEM\ControlCenter\DCHU\InsydeDCHU.dll",
)


def clamp_u8(val: float) -> int:
    return max(0, min(255, int(round(val))))


def hsv_to_rgb(h: float, s: float = 1.0, v: float = 1.0) -> ColorRGB:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return clamp_u8(r * 255), clamp_u8(g * 255), clamp_u8(b * 255)


def lerp_color(c1: ColorRGB, c2: ColorRGB, t: float) -> ColorRGB:
    t = max(0.0, min(1.0, t))
    return (
        clamp_u8(c1[0] + (c2[0] - c1[0]) * t),
        clamp_u8(c1[1] + (c2[1] - c1[1]) * t),
        clamp_u8(c1[2] + (c2[2] - c1[2]) * t),
    )


def sample_palette(palette: list[ColorRGB], pos: float) -> ColorRGB:
    n = len(palette)
    p = (pos % 1.0) * n
    i0 = int(p) % n
    i1 = (i0 + 1) % n
    return lerp_color(palette[i0], palette[i1], p - int(p))


def parse_hex_color(value: str) -> ColorRGB:
    s = value.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Expected #RRGGBB hex color, got: {value!r}")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def rgb_to_hex(color: ColorRGB) -> str:
    return f"#{color[0]:02X}{color[1]:02X}{color[2]:02X}"


def encode_kb6_bytes(
    subcmd: int,
    r: int,
    g: int,
    b: int,
    half_range: bool = False,
) -> tuple[int, int, int, int]:
    """Encode RGB values using Clevo little-endian layout [G, R, B, subcmd].

    Set half_range=True for Clevo EC variants that expect 0..127 per channel.
    """
    r = clamp_u8(r)
    g = clamp_u8(g)
    b = clamp_u8(b)
    if half_range:
        r //= 2
        g //= 2
        b //= 2
    elif r == 0 and g >= 254 and b > 127:
        # Guard against a known Clevo KB6 EC cyan glitch when R=0, G>=254, B>127.
        r = 1
    return g, r, b, subcmd & 0xFF


def _candidate_dchu_paths(explicit_path: str | Path | None = None) -> list[Path]:
    """Return ordered candidate paths where InsydeDCHU.dll may reside."""
    candidates: list[Path] = []
    if explicit_path:
        p = Path(explicit_path).expanduser()
        if p.is_dir():
            p = p / "InsydeDCHU.dll"
        candidates.append(p)
        return candidates

    env_dll = os.environ.get("CLEVO_DCHU_DLL", "").strip()
    if env_dll:
        p = Path(env_dll).expanduser()
        candidates.append(p / "InsydeDCHU.dll" if p.is_dir() else p)

    candidates.append(Path(__file__).with_name("InsydeDCHU.dll"))
    candidates.extend(Path(c) for c in STANDARD_DCHU_CANDIDATES)

    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    driver_repo = sys_root / "System32" / "DriverStore" / "FileRepository"
    if driver_repo.exists():
        matches = sorted(
            driver_repo.glob("acpibridge*.inf_*/InsydeDCHU.dll"),
            key=lambda item: item.stat().st_mtime if item.exists() else 0.0,
            reverse=True,
        )
        candidates.extend(matches)

    for pf_var in ("ProgramFiles", "ProgramW6432"):
        pf_val = os.environ.get(pf_var, "").strip()
        if not pf_val:
            continue
        wa_dir = Path(pf_val) / "WindowsApps"
        try:
            if wa_dir.is_dir():
                for pkg in sorted(wa_dir.glob("CLEVOCO.*"), reverse=True):
                    candidates.append(pkg / "CC" / "InsydeDCHU.dll")
        except OSError:
            pass

    candidates.append(sys_root / "System32" / "InsydeDCHU.dll")
    return candidates


def detect_platform_summary() -> dict[str, object]:
    """Read local non-identifying model strings and Clevo AcpiBridge presence."""
    summary: dict[str, object] = {
        "manufacturer": "",
        "model": "",
        "board": "",
        "acpi_bridges": [],
    }
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
            for field, reg_name in (
                ("manufacturer", "SystemManufacturer"),
                ("model", "SystemProductName"),
                ("board", "BaseBoardProduct"),
            ):
                try:
                    val, _ = winreg.QueryValueEx(key, reg_name)
                    summary[field] = str(val).strip()
                except OSError:
                    pass
    except OSError:
        pass

    bridges: list[str] = []
    for dev in ("CLV0001", "CLV0002"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Enum\ACPI\{dev}"):
                bridges.append(f"ACPI\\{dev}")
        except OSError:
            pass
    summary["acpi_bridges"] = bridges
    return summary


def find_dchu_dll(explicit_path: str | Path | None = None) -> Path:
    """Locate InsydeDCHU.dll automatically or raise a helpful FileNotFoundError."""
    searched = _candidate_dchu_paths(explicit_path)
    for candidate in searched:
        if candidate.is_file():
            return candidate.resolve()

    sample_list = "\n  - ".join(str(p) for p in searched[:6])
    raise FileNotFoundError(
        "InsydeDCHU.dll was not found.\n"
        f"Searched paths:\n  - {sample_list}\n"
        "Fix: install Clevo Control Center / AcpiBridge driver, pass --dll <path>, "
        "set CLEVO_DCHU_DLL, or place InsydeDCHU.dll next to keyboard_rgb.py."
    )


# ---- Windows Autostart & Single-Instance Synchronization ----

def get_pythonw_executable() -> Path:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return exe
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def build_autostart_command(dll_path: str | None = None) -> str:
    pyw = get_pythonw_executable()
    script = Path(__file__).resolve()
    cmd = f'"{pyw}" "{script}" --background'
    if dll_path:
        cmd += f' --dll "{dll_path}"'
    return cmd


def is_autostart_enabled(
    reg_path: str = RUN_REG_PATH,
    value_name: str = RUN_REG_NAME,
) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return bool(str(val).strip())
    except OSError:
        return False


def set_autostart_enabled(
    enabled: bool,
    reg_path: str = RUN_REG_PATH,
    value_name: str = RUN_REG_NAME,
    command: str | None = None,
    dll_path: str | None = None,
) -> None:
    if enabled:
        cmd = command or build_autostart_command(dll_path=dll_path)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, value_name)
        except FileNotFoundError:
            pass


def _kernel32() -> ctypes.WinDLL:
    k32 = getattr(_kernel32, "_cached", None)
    if k32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int32, ctypes.c_wchar_p]
        k32.OpenMutexW.restype = ctypes.c_void_p
        k32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_wchar_p]
        k32.CreateEventW.restype = ctypes.c_void_p
        k32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int32, ctypes.c_wchar_p]
        k32.OpenEventW.restype = ctypes.c_void_p
        k32.SetEvent.argtypes = [ctypes.c_void_p]
        k32.SetEvent.restype = ctypes.c_int32
        k32.ResetEvent.argtypes = [ctypes.c_void_p]
        k32.ResetEvent.restype = ctypes.c_int32
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int32
        _kernel32._cached = k32
    return k32


def _acquire_mutex(name: str) -> int | None:
    """Create a named Win32 mutex; returns handle if acquired, else None if already held."""
    k32 = _kernel32()
    handle = k32.CreateMutexW(None, 1, name)
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return None
    return int(handle)


def _release_handle(handle: int | None) -> None:
    if handle:
        _kernel32().CloseHandle(handle)


def _is_mutex_held(name: str) -> bool:
    k32 = _kernel32()
    handle = k32.OpenMutexW(SYNCHRONIZE, 0, name)
    if handle:
        k32.CloseHandle(handle)
        return True
    return False


def _create_stop_event(name: str = DAEMON_STOP_EVENT_NAME) -> int:
    k32 = _kernel32()
    handle = k32.CreateEventW(None, 1, 0, name)
    if handle:
        k32.ResetEvent(handle)
    return int(handle or 0)


def stop_background_daemon(timeout_s: float = 1.5) -> bool:
    """Signal any running background daemon to exit cleanly and wait briefly."""
    k32 = _kernel32()
    ev = k32.OpenEventW(EVENT_MODIFY_STATE, 0, DAEMON_STOP_EVENT_NAME)
    if ev:
        k32.SetEvent(ev)
        k32.CloseHandle(ev)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _is_mutex_held(DAEMON_MUTEX_NAME):
            return True
        time.sleep(0.04)
    return not _is_mutex_held(DAEMON_MUTEX_NAME)


def spawn_background_daemon(dll_path: str | None = None) -> None:
    """Launch --background detached with no console window."""
    pyw = str(get_pythonw_executable())
    script = str(Path(__file__).resolve())
    cmd = [pyw, script, "--background"]
    if dll_path:
        cmd.extend(["--dll", dll_path])
    flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )


class ClevoKBController:
    """Minimal, safe wrapper around InsydeDCHU.dll SetDCHU_Data(103, ...)."""

    def __init__(
        self,
        dll_path: str | Path | None = None,
        half_range: bool = False,
    ) -> None:
        resolved = find_dchu_dll(dll_path)
        self.dll_path = resolved
        self.half_range = bool(half_range)
        if hasattr(os, "add_dll_directory"):
            self._dll_dir_handle = os.add_dll_directory(str(resolved.parent))
        self._dll = ctypes.WinDLL(str(resolved))
        self._set_data = self._dll.SetDCHU_Data
        self._set_data.argtypes = [
            ctypes.c_int32,
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_int32,
        ]
        self._set_data.restype = ctypes.c_int32

        self._get_buf = getattr(self._dll, "GetDCHU_Data_Buffer", None)
        if self._get_buf is not None:
            self._get_buf.argtypes = [ctypes.c_int32, ctypes.POINTER(ctypes.c_uint8)]
            self._get_buf.restype = ctypes.c_int32

        self._last_zones: SeqColors | None = None
        self._last_brightness: int | None = None

    def read_kb_info(self) -> dict[str, int] | None:
        """Read-only query for WMI command 13 (keyboard hardware type)."""
        if self._get_buf is None:
            return None
        buf = (ctypes.c_uint8 * 256)()
        rc = int(self._get_buf(CMD_KB_TYPE, buf))
        return {
            "rc": rc,
            "flag_byte14": int(buf[14]),
            "kb_type": int(buf[15]),
        }

    def _send(self, b0: int, b1: int, b2: int, subcmd: int) -> int:
        buf = (ctypes.c_uint8 * 4)(b0 & 0xFF, b1 & 0xFF, b2 & 0xFF, subcmd & 0xFF)
        return int(self._set_data(CMD_SET_KBLED, buf, 4))

    def enable_custom_mode(self) -> int:
        """Ensure keyboard is in software-addressable RGB mode (0xE007B001)."""
        return self._send(0x01, 0xB0, 0x07, SUBCMD_MODE)

    def set_brightness(self, percent: int, force: bool = False) -> int:
        pct = max(0, min(100, int(percent)))
        hw_val = clamp_u8(pct * MAX_HW_BRIGHTNESS / 100.0)
        if not force and self._last_brightness == hw_val:
            return CMD_SET_KBLED
        self._last_brightness = hw_val
        return self._send(hw_val, 0x00, 0x00, SUBCMD_BRIGHTNESS)

    def set_zones(self, zones: SeqColors, force: bool = False) -> list[int]:
        """Set Left (0xF0), Center (0xF1), and Right (0xF2) channel values."""
        norm_list: list[ColorRGB] = []
        encoded_list: list[tuple[int, int, int, int]] = []
        for subcmd, (r, g, b) in zip(ZONE_SUBCMDS, zones):
            enc = encode_kb6_bytes(subcmd, r, g, b, half_range=self.half_range)
            encoded_list.append(enc)
            norm_list.append((enc[1], enc[0], enc[2]))
        norm_zones: SeqColors = (norm_list[0], norm_list[1], norm_list[2])

        if not force and self._last_zones == norm_zones:
            return []

        results = [self._send(*enc) for enc in encoded_list]
        self._last_zones = norm_zones
        return results

    def set_color(self, color: ColorRGB, force: bool = False) -> list[int]:
        """Set all keyboard backlight channels to a single uniform RGB color."""
        return self.set_zones((color, color, color), force=force)

    def reset_cache(self) -> None:
        self._last_zones = None
        self._last_brightness = None


# ---- Animation Effects ----

def effect_rainbow(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return hsv_to_rgb(t * 0.25 * speed, 1.0, 1.0)


def effect_cycle(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return hsv_to_rgb(t * 0.10 * speed, 1.0, 1.0)


def effect_breathe_rainbow(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    p = t * 0.45 * speed
    cycle_idx = int(p)
    frac = p - cycle_idx
    val = 0.5 * (1.0 - math.cos(frac * 2.0 * math.pi))
    val = 0.04 + 0.96 * (val ** 1.4)
    hue = (cycle_idx * 0.19) % 1.0
    return hsv_to_rgb(hue, 1.0, val)


def effect_breathe_color(t: float, speed: float, base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    val = 0.5 * (1.0 - math.cos(t * 2.2 * speed))
    val = 0.05 + 0.95 * (val ** 1.4)
    return clamp_u8(base[0] * val), clamp_u8(base[1] * val), clamp_u8(base[2] * val)


AURORA_PALETTE: list[ColorRGB] = [
    (0, 255, 130),
    (0, 210, 255),
    (110, 60, 255),
    (0, 255, 195),
]


def effect_aurora(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return sample_palette(AURORA_PALETTE, t * 0.16 * speed)


CYBERPUNK_PALETTE: list[ColorRGB] = [
    (255, 0, 170),
    (0, 235, 255),
    (155, 0, 255),
    (255, 20, 110),
]


def effect_cyberpunk(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return sample_palette(CYBERPUNK_PALETTE, t * 0.22 * speed)


SUNSET_PALETTE: list[ColorRGB] = [
    (255, 70, 20),
    (255, 165, 0),
    (255, 30, 110),
    (140, 20, 220),
]


def effect_sunset(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return sample_palette(SUNSET_PALETTE, t * 0.15 * speed)


OCEAN_PALETTE: list[ColorRGB] = [
    (0, 50, 255),
    (0, 175, 255),
    (0, 255, 190),
    (15, 90, 240),
]


def effect_ocean(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return sample_palette(OCEAN_PALETTE, t * 0.20 * speed)


def effect_fire(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    s = t * speed
    flicker = 0.55 + 0.25 * math.sin(s * 7.3) + 0.20 * math.sin(s * 13.7)
    flicker = max(0.25, min(1.0, flicker))
    r = clamp_u8(255 * flicker)
    g = clamp_u8((35 + 85 * (flicker ** 2)) * flicker)
    b = clamp_u8(8 * (flicker ** 3))
    return r, g, b


def effect_pulse(t: float, speed: float, base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    cycle = (t * 0.85 * speed) % 1.0
    env = math.exp(-5.0 * cycle)
    r, g, b = base
    if (r, g, b) == (0, 0, 0):
        r, g, b = 0, 220, 255
    return (
        clamp_u8(r * (0.08 + 0.92 * env)),
        clamp_u8(g * (0.08 + 0.92 * env)),
        clamp_u8(b * (0.08 + 0.92 * env)),
    )


def effect_police(t: float, speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    step = int(t * 5.0 * speed) % 4
    if step in (0, 2):
        return 255, 0, 0
    return 0, 60, 255


def effect_sequence_fade(t: float, speed: float, _base: ColorRGB, seq: SeqColors) -> ColorRGB:
    return sample_palette([seq[0], seq[1], seq[2]], t * 0.30 * speed)


def effect_sequence_step(t: float, speed: float, _base: ColorRGB, seq: SeqColors) -> ColorRGB:
    idx = int(t * 1.15 * speed) % 3
    return seq[idx]


def effect_static(_t: float, _speed: float, base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return base


def effect_off(_t: float, _speed: float, _base: ColorRGB, _seq: SeqColors) -> ColorRGB:
    return 0, 0, 0


EFFECTS: dict[str, tuple[str, EffectFn]] = {
    "rainbow": ("Spectrum Flow", effect_rainbow),
    "cycle": ("Slow Rainbow", effect_cycle),
    "breathe": ("Rainbow Breathe", effect_breathe_rainbow),
    "breathe-color": ("Color Breathe", effect_breathe_color),
    "aurora": ("Aurora Glow", effect_aurora),
    "cyberpunk": ("Cyberpunk Neon", effect_cyberpunk),
    "sunset": ("Sunset Drift", effect_sunset),
    "ocean": ("Ocean Tide", effect_ocean),
    "fire": ("Ember Fire", effect_fire),
    "pulse": ("Neon Pulse", effect_pulse),
    "police": ("Red / Blue Flash", effect_police),
    "sequence-fade": ("3-Color Fade", effect_sequence_fade),
    "sequence-step": ("3-Color Step", effect_sequence_step),
    "static": ("Solid / Zones", effect_static),
    "off": ("Lights Off", effect_off),
}

EFFECT_ALIASES = {
    "zones": "static",
    "zone-step": "sequence-step",
    "zone-rotate": "sequence-fade",
}

# Phase delay (seconds at 1.0x speed) between Left, Mid, and Right in --zones mode.
ZONE_PHASE_DT: dict[str, float] = {
    "rainbow": 0.45,
    "cycle": 1.0,
    "breathe": 0.25,
    "breathe-color": 0.25,
    "aurora": 0.65,
    "cyberpunk": 0.55,
    "sunset": 0.70,
    "ocean": 0.60,
    "fire": 0.35,
    "pulse": 0.18,
    "sequence-fade": 1.10,
}


def resolve_effect_key(key: str) -> str:
    k = EFFECT_ALIASES.get(key, key)
    return k if k in EFFECTS else "rainbow"


def compute_effect_zones(
    effect_key: str,
    t: float,
    speed: float,
    base: ColorRGB,
    seq: SeqColors,
    three_zone: bool = False,
) -> SeqColors:
    """Compute (Left, Mid, Right) colors for an effect in 1-zone or 3-zone mode."""
    key = resolve_effect_key(effect_key)
    if not three_zone:
        rgb = EFFECTS[key][1](t, speed, base, seq)
        return rgb, rgb, rgb

    if key == "static":
        return seq
    if key == "off":
        off = (0, 0, 0)
        return off, off, off
    if key == "sequence-step":
        shift = int(t * 1.15 * speed) % 3
        return seq[shift], seq[(shift + 1) % 3], seq[(shift + 2) % 3]
    if key == "police":
        step = int(t * 5.0 * speed) % 4
        if step in (0, 2):
            return (255, 0, 0), (15, 0, 25), (0, 60, 255)
        return (0, 60, 255), (15, 0, 25), (255, 0, 0)

    fn = EFFECTS[key][1]
    phase = ZONE_PHASE_DT.get(key, 0.4) / max(0.05, speed)
    return (
        fn(t, speed, base, seq),
        fn(t + phase, speed, base, seq),
        fn(t + 2.0 * phase, speed, base, seq),
    )


def load_config(config_path: Path = CONFIG_PATH) -> dict:
    defaults = {
        "effect": "rainbow",
        "speed": 1.0,
        "brightness": 100,
        "color": "#00D4FF",
        "left_color": "#FF2A6D",
        "mid_color": "#05D9E8",
        "right_color": "#9D4EDD",
        "three_zone": False,
        "half_range": False,
        "dll_path": "",
        "keep_running_on_close": True,
    }
    try:
        if config_path.exists():
            data = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                defaults.update({k: data[k] for k in defaults if k in data})
    except Exception:
        pass
    defaults["effect"] = resolve_effect_key(str(defaults["effect"]))
    defaults["three_zone"] = bool(defaults["three_zone"])
    defaults["half_range"] = bool(defaults["half_range"])
    defaults["dll_path"] = str(defaults.get("dll_path") or "")
    return defaults


def save_config(cfg: dict, config_path: Path = CONFIG_PATH) -> None:
    try:
        config_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


def _init_controller_with_retry(
    dll_path: str | None = None,
    half_range: bool = False,
    stop_event: int | None = None,
    max_wait_s: float = 30.0,
) -> ClevoKBController | None:
    """Wait for InsydeDCHU/CCDCHUService readiness on early boot without failing."""
    k32 = _kernel32()
    deadline = time.monotonic() + max_wait_s
    while True:
        try:
            kb = ClevoKBController(dll_path=dll_path, half_range=half_range)
            if kb.enable_custom_mode() == CMD_SET_KBLED:
                return kb
        except Exception:
            pass
        if time.monotonic() >= deadline:
            try:
                return ClevoKBController(dll_path=dll_path, half_range=half_range)
            except Exception:
                return None
        if stop_event:
            if k32.WaitForSingleObject(stop_event, 1000) == WAIT_OBJECT_0:
                return None
        else:
            time.sleep(1.0)


def run_background(
    fps: float = 25.0,
    duration: float | None = None,
    dll_path: str | None = None,
) -> int:
    """Run headless animation daemon at boot/logon, reloading config live."""
    if _is_mutex_held(GUI_MUTEX_NAME):
        return 0
    mutex_handle = _acquire_mutex(DAEMON_MUTEX_NAME)
    if mutex_handle is None:
        return 0

    stop_event = _create_stop_event(DAEMON_STOP_EVENT_NAME)
    k32 = _kernel32()

    try:
        cfg = load_config()
        effective_dll = dll_path or (cfg["dll_path"] or None)
        kb = _init_controller_with_retry(
            dll_path=effective_dll,
            half_range=bool(cfg["half_range"]),
            stop_event=stop_event,
        )
        if kb is None:
            return 0

        last_mtime = CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else 0.0
        kb.enable_custom_mode()
        kb.set_brightness(int(cfg["brightness"]), force=True)

        frame_dt = 1.0 / max(1.0, min(60.0, fps))
        t0 = time.monotonic()
        last_tick = t0
        last_cfg_check = t0
        # Re-assert custom mode shortly after boot because OEM hotkeys re-init KB LEDs.
        boot_reassert_marks = [5.0, 15.0, 25.0]
        boot_reassert_idx = 0

        while True:
            now = time.monotonic()
            elapsed = now - t0
            if duration is not None and elapsed >= duration:
                break

            if now - last_tick > 2.0:
                kb.enable_custom_mode()
                kb.set_brightness(int(cfg["brightness"]), force=True)
                kb.reset_cache()
            last_tick = now

            if boot_reassert_idx < len(boot_reassert_marks) and elapsed >= boot_reassert_marks[boot_reassert_idx]:
                kb.enable_custom_mode()
                kb.set_brightness(int(cfg["brightness"]), force=True)
                kb.reset_cache()
                boot_reassert_idx += 1

            if now - last_cfg_check >= 0.5:
                last_cfg_check = now
                try:
                    cur_mtime = CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else 0.0
                except OSError:
                    cur_mtime = last_mtime
                if cur_mtime != last_mtime:
                    last_mtime = cur_mtime
                    cfg = load_config()
                    kb.half_range = bool(cfg["half_range"])
                    kb.set_brightness(int(cfg["brightness"]))
                    kb.reset_cache()

            effect_key = resolve_effect_key(cfg["effect"])
            base_color = parse_hex_color(cfg["color"])
            seq_colors: SeqColors = (
                parse_hex_color(cfg["left_color"]),
                parse_hex_color(cfg["mid_color"]),
                parse_hex_color(cfg["right_color"]),
            )
            zones = compute_effect_zones(
                effect_key,
                elapsed,
                float(cfg["speed"]),
                base_color,
                seq_colors,
                three_zone=bool(cfg["three_zone"]),
            )
            kb.set_zones(zones)

            wait_target = 0.45 if effect_key in ("static", "off") else frame_dt
            spent = time.monotonic() - now
            wait_ms = max(10, int((wait_target - spent) * 1000))
            if k32.WaitForSingleObject(stop_event, wait_ms) == WAIT_OBJECT_0:
                break
    finally:
        _release_handle(stop_event)
        _release_handle(mutex_handle)

    return 0


def run_check(dll_path: str | None = None) -> int:
    """Safely inspect platform Clevo AcpiBridge status, InsydeDCHU.dll, and KB type."""
    plat = detect_platform_summary()
    if plat["manufacturer"] or plat["model"] or plat["board"]:
        print(f"System: {plat['manufacturer']} {plat['model']} (Board: {plat['board'] or 'unknown'})")
    bridges = plat["acpi_bridges"]
    if isinstance(bridges, list) and bridges:
        print(f"Clevo ACPI Bridge: {', '.join(bridges)}")
    else:
        print("Clevo ACPI Bridge: ACPI\\CLV0001/CLV0002 not found in registry (likely not a Clevo DCHU chassis)")

    try:
        kb = ClevoKBController(dll_path=dll_path)
    except Exception as exc:
        print(f"Hardware check failed: {exc}", file=sys.stderr)
        return 1

    print(f"InsydeDCHU.dll: {kb.dll_path}")
    info = kb.read_kb_info()
    if info is None:
        print("GetDCHU_Data_Buffer: not exported by this DLL.")
        return 0

    kb_type = info["kb_type"]
    print(f"WMI Cmd 13 rc={info['rc']} | buf[14]={info['flag_byte14']} | KB Type (buf[15])={kb_type}")
    if kb_type == 6:
        print("Detected KB Type 6: 1-Zone Full-Keyboard RGB (0-255 scale).")
    elif kb_type == 2:
        print("Detected KB Type 2: 3-Zone RGB controller. Use --zones (or tick 3-Zone Keyboard in the GUI).")
    else:
        print(
            "Other KB Type detected. Default 1-zone 0-255 works on many Clevo/Machenike "
            "models; try --zones (Left/Mid/Right) or --half-range (0-127 scale) if needed."
        )
    return 0


def run_cli(args: argparse.Namespace) -> int:
    if args.list:
        print("Available keyboard light effects:")
        for key, (label, _) in EFFECTS.items():
            print(f"  {key:<15} {label}")
        return 0

    if args.check:
        return run_check(dll_path=args.dll)

    if args.stop_background:
        stopped = stop_background_daemon()
        print("Background animation stopped." if stopped else "No background animation was running.")
        return 0

    if args.install_autostart:
        set_autostart_enabled(True, dll_path=args.dll)
        print(f"Autostart enabled: {build_autostart_command(dll_path=args.dll)}")
        return 0

    if args.uninstall_autostart:
        set_autostart_enabled(False)
        print("Autostart disabled.")
        return 0

    if args.background:
        return run_background(fps=args.fps, duration=args.duration, dll_path=args.dll)

    stop_background_daemon()
    kb = ClevoKBController(dll_path=args.dll, half_range=args.half_range)
    kb.enable_custom_mode()
    kb.set_brightness(args.brightness, force=True)

    base_color = parse_hex_color(args.color)
    seq_colors: SeqColors = (
        parse_hex_color(args.left),
        parse_hex_color(args.mid),
        parse_hex_color(args.right),
    )
    raw_key = args.effect
    mapped_key = EFFECT_ALIASES.get(raw_key, raw_key)
    if mapped_key not in EFFECTS:
        print(f"Unknown effect {raw_key!r}. Use --list to see options.", file=sys.stderr)
        return 2

    frame_dt = 1.0 / max(1.0, min(60.0, args.fps))
    t0 = time.monotonic()
    last_tick = t0
    mode_tag = "3-zone" if args.zones else "1-zone"
    scale_tag = "0-127" if args.half_range else "0-255"

    print(
        f"Running '{mapped_key}' ({mode_tag}, {scale_tag}) | speed={args.speed:.2f}x | "
        f"brightness={args.brightness}% | color={rgb_to_hex(base_color)} "
        "(Press Ctrl+C to stop)"
    )

    try:
        while True:
            now = time.monotonic()
            if now - last_tick > 2.0:
                kb.enable_custom_mode()
                kb.set_brightness(args.brightness, force=True)
                kb.reset_cache()
            last_tick = now

            elapsed = now - t0
            if args.duration is not None and elapsed >= args.duration:
                break

            zones = compute_effect_zones(
                mapped_key,
                elapsed,
                args.speed,
                base_color,
                seq_colors,
                three_zone=args.zones,
            )
            kb.set_zones(zones)

            if mapped_key in ("static", "off") and args.duration is None:
                break

            spent = time.monotonic() - now
            sleep_for = max(0.01, frame_dt - spent)
            time.sleep(sleep_for)
    except KeyboardInterrupt:
        print("\nStopped.")

    if args.restore_default:
        kb.enable_custom_mode()
        kb.set_brightness(100, force=True)
        kb.set_color(parse_hex_color(DEFAULT_COLOR_HEX), force=True)

    return 0


def launch_gui(
    smoke_test: bool = False,
    dll_path: str | None = None,
    force_zones: bool | None = None,
    force_half_range: bool | None = None,
) -> int:
    import tkinter as tk
    from tkinter import colorchooser, messagebox, ttk

    if not smoke_test:
        stop_background_daemon()
    gui_mutex = _acquire_mutex(GUI_MUTEX_NAME)
    if gui_mutex is None and not smoke_test:
        return 0

    try:
        cfg = load_config()
        effective_dll = dll_path or (cfg["dll_path"] or None)
        initial_zones = bool(cfg["three_zone"]) if force_zones is None else force_zones
        initial_half = bool(cfg["half_range"]) if force_half_range is None else force_half_range

        root = tk.Tk()
        try:
            kb = ClevoKBController(dll_path=effective_dll, half_range=initial_half)
            kb.enable_custom_mode()
            kb.set_brightness(int(cfg["brightness"]), force=True)
            hw_info = kb.read_kb_info()
        except Exception as exc:
            if smoke_test:
                root.destroy()
                raise
            root.withdraw()
            messagebox.showerror("Keyboard RGB Animator - Driver Error", str(exc))
            root.destroy()
            return 1

        root.title("Machenike / Clevo Keyboard RGB Animator")
        root.minsize(510, 650)
        root.resizable(False, False)
        root.configure(bg="#151821")

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Dark.TFrame", background="#151821")
        style.configure("Card.TFrame", background="#1E2230")
        style.configure("Dark.TLabel", background="#151821", foreground="#E8ECF4", font=("Segoe UI", 10))
        style.configure("Header.TLabel", background="#151821", foreground="#FFFFFF", font=("Segoe UI", 14, "bold"))
        style.configure("Sub.TLabel", background="#151821", foreground="#96A0B8", font=("Segoe UI", 9))
        style.configure("Card.TLabel", background="#1E2230", foreground="#E8ECF4", font=("Segoe UI", 10))
        style.configure(
            "Card.TCheckbutton",
            background="#1E2230",
            foreground="#E8ECF4",
            font=("Segoe UI", 9),
        )
        style.map("Card.TCheckbutton", background=[("active", "#1E2230")])
        style.configure("TScale", background="#1E2230", troughcolor="#11141C")

        effect_var = tk.StringVar(value=cfg["effect"])
        speed_var = tk.DoubleVar(value=float(cfg["speed"]))
        bright_var = tk.IntVar(value=int(cfg["brightness"]))
        running_var = tk.BooleanVar(value=True)
        autostart_var = tk.BooleanVar(value=is_autostart_enabled())
        keep_bg_var = tk.BooleanVar(value=bool(cfg.get("keep_running_on_close", True)))
        zones_var = tk.BooleanVar(value=initial_zones)
        half_range_var = tk.BooleanVar(value=initial_half)
        base_color_box = [parse_hex_color(cfg["color"])]
        seq_color_boxes: list[ColorRGB] = [
            parse_hex_color(cfg["left_color"]),
            parse_hex_color(cfg["mid_color"]),
            parse_hex_color(cfg["right_color"]),
        ]
        spawn_on_exit = [False]

        if hw_info is not None:
            hw_text = f"Hardware: Clevo SetKBLED (KB Type {hw_info['kb_type']})"
        else:
            hw_text = "Hardware: Clevo SetKBLED (InsydeDCHU cmd=103)"

        # Header
        top = ttk.Frame(root, style="Dark.TFrame", padding=(18, 12, 18, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Keyboard RGB Animator", style="Header.TLabel").pack(anchor="w")
        ttk.Label(top, text=hw_text, style="Sub.TLabel").pack(anchor="w", pady=(2, 0))

        # Live 3-segment Keyboard Preview Bar
        preview_wrap = ttk.Frame(root, style="Dark.TFrame", padding=(18, 6, 18, 8))
        preview_wrap.pack(fill="x")
        preview = tk.Canvas(
            preview_wrap,
            height=44,
            bg="#10131B",
            highlightthickness=1,
            highlightbackground="#2E3548",
        )
        preview.pack(fill="x")
        preview_rects = [0, 0, 0]
        preview_text = [0]

        def init_preview_rects(_event=None) -> None:
            preview.delete("all")
            w = max(320, preview.winfo_width())
            inner_w = w - 12
            seg = inner_w / 3.0
            for idx in range(3):
                x0 = 6 + idx * seg
                x1 = 6 + (idx + 1) * seg
                preview_rects[idx] = preview.create_rectangle(x0, 6, x1, 38, fill="#00FF23", outline="")
            preview_text[0] = preview.create_text(
                w / 2.0,
                22,
                text="LIVE KEYBOARD COLOR",
                fill="#FFFFFF",
                font=("Segoe UI", 8, "bold"),
            )

        preview.bind("<Configure>", init_preview_rects)

        def persist_now() -> None:
            if smoke_test:
                return
            save_config(
                {
                    "effect": effect_var.get(),
                    "speed": round(float(speed_var.get()), 2),
                    "brightness": int(round(bright_var.get())),
                    "color": rgb_to_hex(base_color_box[0]),
                    "left_color": rgb_to_hex(seq_color_boxes[0]),
                    "mid_color": rgb_to_hex(seq_color_boxes[1]),
                    "right_color": rgb_to_hex(seq_color_boxes[2]),
                    "three_zone": bool(zones_var.get()),
                    "half_range": bool(half_range_var.get()),
                    "dll_path": str(effective_dll or ""),
                    "keep_running_on_close": bool(keep_bg_var.get()),
                }
            )

        # Effects Grid Card
        eff_card = ttk.Frame(root, style="Card.TFrame", padding=14)
        eff_card.pack(fill="x", padx=18, pady=6)
        ttk.Label(eff_card, text="Animation / Mode", style="Card.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 8)
        )

        effect_buttons: dict[str, tk.Button] = {}

        def refresh_effect_buttons() -> None:
            cur = effect_var.get()
            for key, btn in effect_buttons.items():
                if key == cur:
                    btn.configure(bg="#3D7EFF", fg="#FFFFFF", activebackground="#548EFF")
                else:
                    btn.configure(bg="#272D3F", fg="#D5DCEB", activebackground="#333B52")

        def select_effect(key: str) -> None:
            effect_var.set(key)
            running_var.set(True)
            pause_btn.configure(text="Pause")
            refresh_effect_buttons()
            persist_now()

        for idx, (key, (label, _)) in enumerate(EFFECTS.items()):
            r = 1 + idx // 3
            c = idx % 3
            btn = tk.Button(
                eff_card,
                text=label,
                command=lambda k=key: select_effect(k),
                relief="flat",
                bd=0,
                padx=6,
                pady=7,
                font=("Segoe UI", 9),
                cursor="hand2",
            )
            btn.grid(row=r, column=c, sticky="ew", padx=3, pady=3)
            eff_card.columnconfigure(c, weight=1)
            effect_buttons[key] = btn
        refresh_effect_buttons()

        # Sliders, Color Pickers & Options Card
        ctrl_card = ttk.Frame(root, style="Card.TFrame", padding=14)
        ctrl_card.pack(fill="x", padx=18, pady=6)
        ctrl_card.columnconfigure(1, weight=1)

        speed_lbl = ttk.Label(ctrl_card, text=f"Speed: {speed_var.get():.1f}x", style="Card.TLabel", width=15)
        speed_lbl.grid(row=0, column=0, sticky="w", pady=4)
        speed_scale = ttk.Scale(
            ctrl_card,
            from_=0.2,
            to=3.0,
            variable=speed_var,
            command=lambda _v: speed_lbl.configure(text=f"Speed: {speed_var.get():.1f}x"),
        )
        speed_scale.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=4)

        bright_lbl = ttk.Label(ctrl_card, text=f"Brightness: {bright_var.get()}%", style="Card.TLabel", width=15)
        bright_lbl.grid(row=1, column=0, sticky="w", pady=4)

        def on_brightness(_val=None) -> None:
            val = int(round(bright_var.get()))
            bright_lbl.configure(text=f"Brightness: {val}%")
            kb.set_brightness(val)

        bright_scale = ttk.Scale(
            ctrl_card,
            from_=0,
            to=100,
            variable=bright_var,
            command=on_brightness,
        )
        bright_scale.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=4)

        # Single Custom Color Row
        color_row = ttk.Frame(ctrl_card, style="Card.TFrame")
        color_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 8))

        swatch_preview = tk.Label(
            color_row,
            width=3,
            bg=rgb_to_hex(base_color_box[0]),
            relief="solid",
            bd=1,
        )
        swatch_preview.pack(side="left", padx=(0, 8))

        def apply_custom_color(rgb: ColorRGB) -> None:
            base_color_box[0] = rgb
            swatch_preview.configure(bg=rgb_to_hex(rgb))
            if effect_var.get() not in ("static", "breathe-color", "pulse"):
                select_effect("static")
            else:
                persist_now()

        def pick_color() -> None:
            chosen = colorchooser.askcolor(color=rgb_to_hex(base_color_box[0]), title="Choose Keyboard Color")
            if chosen and chosen[0]:
                r, g, b = (clamp_u8(chosen[0][0]), clamp_u8(chosen[0][1]), clamp_u8(chosen[0][2]))
                apply_custom_color((r, g, b))

        tk.Button(
            color_row,
            text="Pick Color...",
            command=pick_color,
            bg="#2B3245",
            fg="#FFFFFF",
            activebackground="#3A435C",
            relief="flat",
            padx=10,
            pady=4,
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left", padx=(0, 8))

        quick_hexes = ["#FF1E1E", "#FF8800", "#FFD000", "#00FF44", "#00E5FF", "#2B6BFF", "#A020F0", "#FF1493", "#FFFFFF"]
        for hx in quick_hexes:
            rgb = parse_hex_color(hx)
            tk.Button(
                color_row,
                bg=hx,
                width=2,
                relief="flat",
                command=lambda c=rgb: apply_custom_color(c),
                cursor="hand2",
            ).pack(side="left", padx=2)

        # 3-Color Sequence / Zone Pickers
        seq_row = ttk.Frame(ctrl_card, style="Card.TFrame")
        seq_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        ttk.Label(seq_row, text="3-Color / Zones:", style="Card.TLabel").pack(side="left", padx=(0, 8))

        seq_swatches: list[tk.Label] = []
        seq_titles = ("Left / C1", "Mid / C2", "Right / C3")

        def pick_seq_color(idx: int) -> None:
            chosen = colorchooser.askcolor(
                color=rgb_to_hex(seq_color_boxes[idx]),
                title=f"Choose {seq_titles[idx]}",
            )
            if chosen and chosen[0]:
                rgb = (clamp_u8(chosen[0][0]), clamp_u8(chosen[0][1]), clamp_u8(chosen[0][2]))
                seq_color_boxes[idx] = rgb
                seq_swatches[idx].configure(bg=rgb_to_hex(rgb))
                target_default = "static" if zones_var.get() else "sequence-fade"
                if effect_var.get() not in ("static", "sequence-fade", "sequence-step"):
                    select_effect(target_default)
                else:
                    persist_now()

        for s_idx, s_title in enumerate(seq_titles):
            sw = tk.Label(
                seq_row,
                width=2,
                bg=rgb_to_hex(seq_color_boxes[s_idx]),
                relief="solid",
                bd=1,
            )
            sw.pack(side="left", padx=(0, 4))
            seq_swatches.append(sw)
            tk.Button(
                seq_row,
                text=s_title,
                command=lambda i=s_idx: pick_seq_color(i),
                bg="#2B3245",
                fg="#FFFFFF",
                activebackground="#3A435C",
                relief="flat",
                padx=7,
                pady=3,
                font=("Segoe UI", 8),
                cursor="hand2",
            ).pack(side="left", padx=(0, 8))

        # Startup / Background Options
        opt_row1 = ttk.Frame(ctrl_card, style="Card.TFrame")
        opt_row1.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(4, 0))

        def on_autostart_toggle() -> None:
            enabled = bool(autostart_var.get())
            set_autostart_enabled(enabled, dll_path=effective_dll)
            status_var.set("Startup ON" if enabled else "Startup OFF")

        ttk.Checkbutton(
            opt_row1,
            text="Start automatically on Windows login",
            variable=autostart_var,
            command=on_autostart_toggle,
            style="Card.TCheckbutton",
        ).pack(side="left")

        ttk.Checkbutton(
            opt_row1,
            text="Run in background on close",
            variable=keep_bg_var,
            command=persist_now,
            style="Card.TCheckbutton",
        ).pack(side="right")

        # Hardware Compatibility Options
        opt_row2 = ttk.Frame(ctrl_card, style="Card.TFrame")
        opt_row2.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(4, 0))

        def on_compat_toggle() -> None:
            kb.half_range = bool(half_range_var.get())
            kb.reset_cache()
            persist_now()

        ttk.Checkbutton(
            opt_row2,
            text="3-Zone Keyboard (Left / Mid / Right)",
            variable=zones_var,
            command=on_compat_toggle,
            style="Card.TCheckbutton",
        ).pack(side="left")

        ttk.Checkbutton(
            opt_row2,
            text="7-bit Scale (0-127, older Clevo)",
            variable=half_range_var,
            command=on_compat_toggle,
            style="Card.TCheckbutton",
        ).pack(side="right")

        # Footer controls
        footer = ttk.Frame(root, style="Dark.TFrame", padding=(18, 8, 18, 12))
        footer.pack(fill="x")

        pause_btn = tk.Button(
            footer,
            text="Pause",
            width=9,
            bg="#2B3245",
            fg="#FFFFFF",
            activebackground="#3A435C",
            relief="flat",
            pady=6,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )

        def toggle_pause() -> None:
            running_var.set(not running_var.get())
            pause_btn.configure(text="Pause" if running_var.get() else "Resume")

        pause_btn.configure(command=toggle_pause)
        pause_btn.pack(side="left")

        def run_in_background_now() -> None:
            running_var.set(True)
            persist_now()
            spawn_on_exit[0] = True
            root.destroy()

        tk.Button(
            footer,
            text="Run in Background",
            command=run_in_background_now,
            width=16,
            bg="#2F6FED",
            fg="#FFFFFF",
            activebackground="#4480F5",
            relief="flat",
            pady=6,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=6)

        def stop_and_quit() -> None:
            persist_now()
            spawn_on_exit[0] = False
            root.destroy()

        tk.Button(
            footer,
            text="Stop & Quit",
            command=stop_and_quit,
            width=11,
            bg="#2B3245",
            fg="#FFFFFF",
            activebackground="#3A435C",
            relief="flat",
            pady=6,
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left")

        status_var = tk.StringVar(value="Running")
        ttk.Label(footer, textvariable=status_var, style="Sub.TLabel").pack(side="right")

        t0 = time.monotonic()
        last_tick = [t0]
        frame_count = [0]

        def tick() -> None:
            now = time.monotonic()
            if now - last_tick[0] > 2.0:
                kb.enable_custom_mode()
                kb.set_brightness(int(round(bright_var.get())), force=True)
                kb.reset_cache()
            last_tick[0] = now

            if running_var.get() or effect_var.get() in ("static", "off"):
                key = effect_var.get()
                label, _ = EFFECTS[key]
                seq_tuple: SeqColors = (
                    seq_color_boxes[0],
                    seq_color_boxes[1],
                    seq_color_boxes[2],
                )
                zones = compute_effect_zones(
                    key,
                    now - t0,
                    float(speed_var.get()),
                    base_color_box[0],
                    seq_tuple,
                    three_zone=bool(zones_var.get()),
                )
                try:
                    kb.set_zones(zones)
                    if frame_count[0] % 15 == 0:
                        status_var.set(label)
                except Exception as exc:
                    status_var.set(f"Error: {exc}")
                    running_var.set(False)
                    pause_btn.configure(text="Resume")

                if preview_rects[0]:
                    for idx in range(3):
                        preview.itemconfigure(preview_rects[idx], fill=rgb_to_hex(zones[idx]))
                    mid = zones[1]
                    lum = 0.299 * mid[0] + 0.587 * mid[1] + 0.114 * mid[2]
                    preview.itemconfigure(preview_text[0], fill="#11141C" if lum > 155 else "#FFFFFF")
                    if zones_var.get():
                        preview.itemconfigure(
                            preview_text[0],
                            text=f"{rgb_to_hex(zones[0])}   |   {rgb_to_hex(zones[1])}   |   {rgb_to_hex(zones[2])}",
                        )
                    else:
                        preview.itemconfigure(preview_text[0], text=f"{label.upper()}  •  {rgb_to_hex(mid)}")

            frame_count[0] += 1
            if smoke_test and frame_count[0] >= 5:
                spawn_on_exit[0] = False
                root.destroy()
                return

            spent_ms = int((time.monotonic() - now) * 1000)
            delay = max(18, 40 - spent_ms)
            root.after(delay, tick)

        def on_close() -> None:
            persist_now()
            spawn_on_exit[0] = bool(keep_bg_var.get() and running_var.get())
            root.destroy()

        root.protocol("WM_DELETE_WINDOW", on_close)
        root.after(20, tick)
        root.mainloop()
    finally:
        _release_handle(gui_mutex)

    if spawn_on_exit[0] and not smoke_test:
        spawn_background_daemon(dll_path=effective_dll)
    return 0


def build_parser() -> argparse.ArgumentParser:
    cfg = load_config()
    p = argparse.ArgumentParser(
        description="Machenike / Clevo Keyboard RGB Animator (InsydeDCHU cmd=103)"
    )
    p.add_argument("--cli", action="store_true", help="Run headless in terminal without GUI")
    p.add_argument("--check", action="store_true", help="Print detected InsydeDCHU.dll path and WMI KB type")
    p.add_argument("--dll", default=None, help="Explicit path to InsydeDCHU.dll")
    p.add_argument(
        "--zones",
        action="store_true",
        default=bool(cfg["three_zone"]),
        help="Send independent Left/Mid/Right colors (for 3-zone Clevo models)",
    )
    p.add_argument(
        "--half-range",
        action="store_true",
        default=bool(cfg["half_range"]),
        help="Scale RGB channels 0-127 instead of 0-255 (for older 7-bit Clevo EC variants)",
    )
    p.add_argument("--background", action="store_true", help="Run silently in background with live config reload")
    p.add_argument("--stop-background", action="store_true", help="Stop any running background animation")
    p.add_argument("--install-autostart", action="store_true", help="Enable automatic start on Windows login")
    p.add_argument("--uninstall-autostart", action="store_true", help="Disable automatic start on Windows login")
    p.add_argument("--list", action="store_true", help="List available effects and exit")
    p.add_argument("--effect", default=None, help=f"Effect name (default: {cfg['effect']})")
    p.add_argument("--speed", type=float, default=float(cfg["speed"]), help="Speed multiplier (default: 1.0)")
    p.add_argument("--brightness", type=int, default=int(cfg["brightness"]), help="Brightness 0-100 (default: 100)")
    p.add_argument("--color", default=cfg["color"], help="Custom color #RRGGBB (used by static/breathe-color/pulse)")
    p.add_argument("--left", default=cfg["left_color"], help="Zone 1 / Sequence color 1 #RRGGBB")
    p.add_argument("--mid", default=cfg["mid_color"], help="Zone 2 / Sequence color 2 #RRGGBB")
    p.add_argument("--right", default=cfg["right_color"], help="Zone 3 / Sequence color 3 #RRGGBB")
    p.add_argument("--fps", type=float, default=25.0, help="Animation FPS (default: 25)")
    p.add_argument("--duration", type=float, default=None, help="Run for N seconds then exit")
    p.add_argument("--restore-default", action="store_true", help="Restore boot green color on CLI exit")
    p.add_argument("--smoke-test-gui", action="store_true", help=argparse.SUPPRESS)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if (
        args.list
        or args.check
        or args.cli
        or args.background
        or args.stop_background
        or args.install_autostart
        or args.uninstall_autostart
        or args.effect is not None
        or args.duration is not None
    ):
        if args.effect is None:
            args.effect = load_config()["effect"]
        return run_cli(args)
    return launch_gui(
        smoke_test=args.smoke_test_gui,
        dll_path=args.dll,
        force_zones=args.zones if "--zones" in sys.argv else None,
        force_half_range=args.half_range if "--half-range" in sys.argv else None,
    )


if __name__ == "__main__":
    raise SystemExit(main())
