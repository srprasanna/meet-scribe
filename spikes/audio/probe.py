"""Throwaway spike: can Windows per-app loopback hear remote speakers in a meeting?

    python probe.py selftest                             prove isolation with two tone processes
    python probe.py list                                 apps with active audio, trees, devices
    python probe.py run --app teams|browser --label X    record a guided 100-second test

Plain ctypes + WASAPI, standard library only, one file so it can be copied to another machine.
WAV files go under %TEMP%. The JSON in results/ holds numbers, process names and device roles:
no audio, no window or meeting titles, and no device names (they can contain a person's name).
"""

import argparse
import contextlib
import ctypes as C
import json
import math
import re
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import uuid
import wave
import winreg
from array import array
from collections import Counter
from ctypes import wintypes as W
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

RATE = 48_000  # every stream is 16-bit stereo at this rate; Windows converts
TICKS = 10_000_000  # WASAPI timestamps are in 100 ns units
GAP_FRAMES = RATE // 100  # a hole longer than 10 ms counts as a gap
SILENT_DBFS = -80.0  # at or below this peak a source is "pure silence"
SOUND_DBFS = -60.0  # at or above this peak a source "had sound"
TONE_HZ = 3000
RESULTS = Path(__file__).resolve().parent / "results"
ROLES = ("console", "multimedia", "communications")
RENDER, CAPTURE = 0, 1
FLOWS = ("output", "microphone")
TEAMS = {"ms-teams.exe", "teams.exe"}
BROWSERS = {
    "msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe",
}  # fmt: skip

# --------------------------------------------------------------------------- Win32 / COM plumbing

ole32 = C.WinDLL("ole32")
k32 = C.WinDLL("kernel32", use_last_error=True)
mmdevapi = C.WinDLL("mmdevapi")
k32.OpenProcess.restype = W.HANDLE
k32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
k32.CloseHandle.argtypes = [W.HANDLE]
k32.GetCurrentProcess.restype = W.HANDLE
k32.IsWow64Process2.argtypes = [W.HANDLE, C.POINTER(W.USHORT), C.POINTER(W.USHORT)]
k32.GetProcessTimes.argtypes = [W.HANDLE] + [C.POINTER(C.c_uint64)] * 4
k32.CreateToolhelp32Snapshot.restype = W.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [W.DWORD, W.DWORD]
k32.CreateEventW.restype = W.HANDLE
k32.CreateEventW.argtypes = [C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
k32.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
ole32.CoTaskMemFree.argtypes = [C.c_void_p]


def guid(text: str):
    return (C.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


CLSID_ENUMERATOR = guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_ENUMERATOR = guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_AUDIO_CLIENT = guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_CAPTURE_CLIENT = guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
IID_RENDER_CLIENT = guid("F294ACFC-3146-4483-A7BF-ADDCA7C260E2")
IID_SESSION_MANAGER2 = guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_SESSION_CONTROL2 = guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
IID_METER = guid("C02216F6-8C67-4B5B-9D00-D008E73E0064")
HANDLER_IIDS = {
    bytes(guid("00000000-0000-0000-C000-000000000046")),  # IUnknown
    bytes(guid("41D949AB-9862-444A-80F6-C261334DA5EB")),  # activation completion handler
    bytes(guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")),  # IAgileObject: any thread may call us
}
DEVICE_PROPS = "A45C254E-DF1C-4EFD-8020-67D146A850E0"
ENDPOINT_PROPS = "1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E"
FORM_FACTORS = (
    "network", "speakers", "line", "headphones", "microphone", "headset", "handset",
    "digital", "spdif", "display-audio", "unknown",
)  # fmt: skip

HR_NAMES = {
    0x80070005: "E_ACCESSDENIED",
    0x80070057: "E_INVALIDARG",
    0x80070490: "E_NOTFOUND",
    0x80004001: "E_NOTIMPL",
    0x8000000E: "E_ILLEGAL_METHOD_CALL",
    0x800705B4: "TIMEOUT",
    0x88890004: "AUDCLNT_E_DEVICE_INVALIDATED",
    0x88890008: "AUDCLNT_E_UNSUPPORTED_FORMAT",
    0x8889000A: "AUDCLNT_E_DEVICE_IN_USE",
    0x88890010: "AUDCLNT_E_SERVICE_NOT_RUNNING",
}


class HResultError(Exception):
    def __init__(self, stage: str, hr: int):
        self.stage, self.hr = stage, hr & 0xFFFFFFFF
        self.code = f"0x{self.hr:08X}"
        self.label = HR_NAMES.get(self.hr, "")
        super().__init__(f"{stage}: {self.code} {self.label}".rstrip())


def check(stage: str, hr: int) -> int:
    if hr < 0:
        raise HResultError(stage, hr)
    return hr


class Com:
    """A COM pointer called by vtable index."""

    def __init__(self, ptr: C.c_void_p):
        self.ptr = ptr

    def call(self, index: int, stage: str, *args) -> int:
        vtable = C.cast(self.ptr, C.POINTER(C.POINTER(C.c_void_p)))[0]
        proto = C.WINFUNCTYPE(C.c_long, C.c_void_p, *(type(a) for a in args))
        return check(stage, proto(vtable[index])(self.ptr, *args))

    def out(self, index: int, stage: str, *args) -> Com:
        """Call a method whose last parameter returns an interface."""
        ptr = C.c_void_p()
        self.call(index, stage, *args, C.pointer(ptr))
        return Com(ptr)

    def query(self, iid) -> Com:
        return self.out(0, "QueryInterface", C.pointer(iid))

    def release(self) -> None:
        if self.ptr:
            vtable = C.cast(self.ptr, C.POINTER(C.POINTER(C.c_void_p)))[0]
            C.WINFUNCTYPE(C.c_ulong, C.c_void_p)(vtable[2])(self.ptr)
            self.ptr = C.c_void_p()


class PropVariant(C.Structure):
    class _Value(C.Union):
        class _Blob(C.Structure):
            _fields_ = (("size", W.ULONG), ("data", C.c_void_p))

        _fields_ = (("text", C.c_wchar_p), ("uint", W.ULONG), ("blob", _Blob))

    _fields_ = (("vt", W.USHORT), ("reserved", W.USHORT * 3), ("value", _Value))


class PropertyKey(C.Structure):
    _fields_ = (("fmtid", C.c_ubyte * 16), ("pid", W.DWORD))


class WaveFormat(C.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = (
        ("tag", W.WORD), ("channels", W.WORD), ("rate", W.DWORD), ("bytes_per_sec", W.DWORD),
        ("block", W.WORD), ("bits", W.WORD), ("extra", W.WORD),
    )  # fmt: skip


class LoopbackParams(C.Structure):  # AUDIOCLIENT_ACTIVATION_PARAMS
    _fields_ = (("kind", W.DWORD), ("pid", W.DWORD), ("mode", W.DWORD))


PCM16 = WaveFormat(1, 2, RATE, RATE * 4, 4, 16, 0)


def com_init() -> None:
    ole32.CoInitializeEx(None, 0)  # multithreaded apartment


_freq = C.c_int64()
k32.QueryPerformanceFrequency(C.byref(_freq))


def now() -> int:
    """The clock WASAPI stamps packets with: QPC in 100 ns units."""
    t = C.c_int64()
    k32.QueryPerformanceCounter(C.byref(t))
    return t.value * TICKS // _freq.value


# --------------------------------------------------------------------------- devices and sessions


@dataclass
class Device:
    com: Com
    id: str
    flow: int
    name: str  # shown on screen only, never saved
    form: str
    bus: str
    roles: list[str]

    def describe(self) -> dict:
        return {"flow": FLOWS[self.flow], "form": self.form, "bus": self.bus, "roles": self.roles}

    def __str__(self) -> str:
        return f"{self.name}  [default for: {', '.join(self.roles) or 'nothing'}]"


def enumerator() -> Com:
    ptr = C.c_void_p()
    hr = ole32.CoCreateInstance(
        C.byref(CLSID_ENUMERATOR), None, 23, C.byref(IID_ENUMERATOR), C.byref(ptr)
    )
    check("create device enumerator", hr)
    return Com(ptr)


def device_id(dev: Com) -> str:
    text = C.c_void_p()
    dev.call(5, "device id", C.pointer(text))
    value = C.wstring_at(text.value or 0)
    ole32.CoTaskMemFree(text)
    return value


def prop(store: Com, fmtid: str, pid: int):
    value = PropVariant()
    store.call(5, "device property", C.pointer(PropertyKey(guid(fmtid), pid)), C.pointer(value))
    result = None  # read only the member that is set: the others are not valid pointers
    if value.vt == 31:
        result = value.value.text
    elif value.vt == 19:
        result = value.value.uint
    ole32.PropVariantClear(C.byref(value))
    return result


def devices() -> list[Device]:
    enum = enumerator()
    found = []
    for flow in (RENDER, CAPTURE):
        defaults = {}
        for number, role in enumerate(ROLES):
            with contextlib.suppress(HResultError):  # no default device for this role
                dev = enum.out(4, "default device", C.c_int(flow), C.c_int(number))
                defaults[role] = device_id(dev)
        group = enum.out(3, "list devices", C.c_int(flow), W.DWORD(1))
        count = W.UINT()
        group.call(3, "count devices", C.pointer(count))
        for i in range(count.value):
            dev = group.out(4, "get device", W.UINT(i))
            ident = device_id(dev)
            store = dev.out(4, "open device properties", W.DWORD(0))
            form = prop(store, ENDPOINT_PROPS, 0)
            found.append(
                Device(
                    dev,
                    ident,
                    flow,
                    prop(store, DEVICE_PROPS, 14) or "?",
                    FORM_FACTORS[form] if form is not None and form < 11 else "unknown",
                    prop(store, DEVICE_PROPS, 24) or "?",
                    [r for r, d in defaults.items() if d == ident],
                )
            )
    return found


@dataclass
class Session:
    device: Device
    pid: int
    active: bool
    meter: Com

    def level(self) -> float:
        value = C.c_float()
        self.meter.call(3, "session meter", C.pointer(value))
        return value.value


def sessions(devs: list[Device]) -> list[Session]:
    found = []
    for dev in devs:
        try:
            manager = dev.com.out(
                3, "session manager", C.pointer(IID_SESSION_MANAGER2), W.DWORD(23), C.c_void_p()
            )
            listing = manager.out(5, "list sessions")
            count = C.c_int()
            listing.call(3, "count sessions", C.pointer(count))
        except HResultError:
            continue  # the device went away
        for i in range(count.value):
            with contextlib.suppress(HResultError):  # the session ended while we looked
                control = listing.out(4, "get session", C.c_int(i))
                state, pid = C.c_int(), W.DWORD()
                control.call(3, "session state", C.pointer(state))
                control2 = control.query(IID_SESSION_CONTROL2)
                control2.call(14, "session process", C.pointer(pid))
                meter = control.query(IID_METER)
                found.append(Session(dev, pid.value, state.value == 1, meter))
                control2.release()
                control.release()
        listing.release()
        manager.release()
    return found


# --------------------------------------------------------------------------- processes


class ProcessEntry(C.Structure):
    _fields_ = (
        ("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD), ("heap", C.c_size_t),
        ("module", W.DWORD), ("threads", W.DWORD), ("parent", W.DWORD), ("priority", W.LONG),
        ("flags", W.DWORD), ("exe", W.WCHAR * 260),
    )  # fmt: skip


def created(pid: int) -> int:
    handle = k32.OpenProcess(0x1000, False, pid)
    if not handle:
        return 0
    times = [C.c_uint64() for _ in range(4)]
    k32.GetProcessTimes(handle, *(C.byref(t) for t in times))
    k32.CloseHandle(handle)
    return times[0].value


class Processes:
    def __init__(self):
        self.names: dict[int, str] = {}
        self.parents: dict[int, int] = {}
        snapshot = k32.CreateToolhelp32Snapshot(2, 0)
        entry = ProcessEntry(size=C.sizeof(ProcessEntry))
        more = k32.Process32FirstW(W.HANDLE(snapshot), C.byref(entry))
        while more:
            self.names[entry.pid] = entry.exe
            self.parents[entry.pid] = entry.parent
            more = k32.Process32NextW(W.HANDLE(snapshot), C.byref(entry))
        k32.CloseHandle(snapshot)

    def name(self, pid: int) -> str:
        return self.names.get(pid, "?") if pid else "(system sounds)"

    def parent(self, pid: int) -> int:
        """The real parent, or 0: Windows reuses ids, so a younger 'parent' is someone else."""
        parent = self.parents.get(pid, 0)
        if parent == pid or parent not in self.names:
            return 0
        parent_time, child_time = created(parent), created(pid)
        return 0 if parent_time and child_time and parent_time > child_time else parent

    def children(self, pid: int) -> list[int]:
        return [p for p, parent in self.parents.items() if parent == pid and self.parent(p) == pid]

    def tree(self, root: int) -> list[int]:
        found = [root]
        for pid in found:
            found += [p for p in self.children(pid) if p not in found]
        return found

    def show(self, root: int, playing: set[int], depth: int = 0) -> None:
        mark = "  <- audio session" if root in playing else ""
        print(f"      {'  ' * depth}{self.name(root)} ({root}){mark}")
        for pid in self.children(root):
            self.show(pid, playing, depth + 1)

    def app_root(self, pid: int) -> tuple[str, int]:
        """Which app a session belongs to, and the top process of that app."""
        name = self.name(pid).lower()
        top = pid
        while (up := self.parent(top)) and self.name(up).lower() == name:
            top = up
        if name in BROWSERS:
            return "browser", top
        teams, step = 0, pid
        while step and self.name(step).lower() not in BROWSERS:
            if self.name(step).lower() in TEAMS:
                teams = step
            step = self.parent(step)
        return ("teams", teams) if teams else ("other", top)


# --------------------------------------------------------------------------- opening streams

LOOPBACK, EVENTS, CONVERT = 0x00020000, 0x00040000, 0x80000000 | 0x08000000


class _Handler(C.Structure):
    _fields_ = (("vtable", C.c_void_p),)


def activate_process_loopback(pid: int) -> Com:
    """ActivateAudioInterfaceAsync for one process and everything it started."""
    done = threading.Event()

    def query(this, iid, out):
        known = C.string_at(iid, 16) in HANDLER_IIDS
        C.cast(out, C.POINTER(C.c_void_p))[0] = this if known else None
        return 0 if known else -2147467262  # E_NOINTERFACE

    def completed(_this, _operation):
        done.set()
        return 0

    ptr, long, ulong = C.c_void_p, C.c_long, C.c_ulong
    methods = (
        C.WINFUNCTYPE(long, ptr, ptr, ptr)(query),
        C.WINFUNCTYPE(ulong, ptr)(lambda _this: 1),
        C.WINFUNCTYPE(ulong, ptr)(lambda _this: 1),
        C.WINFUNCTYPE(long, ptr, ptr)(completed),
    )
    vtable = (ptr * 4)(*(C.cast(m, ptr) for m in methods))
    handler = _Handler(C.addressof(vtable))
    _keep_alive.append((methods, vtable, handler))  # Windows may release it later than we return

    params = LoopbackParams(1, pid, 0)  # process loopback, include the whole process tree
    variant = PropVariant(vt=65)  # VT_BLOB
    variant.value.blob.size = C.sizeof(params)
    variant.value.blob.data = C.addressof(params)
    operation = ptr()
    hr = mmdevapi.ActivateAudioInterfaceAsync(
        C.c_wchar_p("VAD\\Process_Loopback"), C.byref(IID_AUDIO_CLIENT), C.byref(variant),
        C.byref(handler), C.byref(operation),
    )  # fmt: skip
    check("start per-app activation", hr)
    if not done.wait(5):
        raise HResultError("wait for per-app activation", 0x800705B4)
    op = Com(operation)
    result, client = C.c_long(), ptr()
    op.call(3, "read per-app activation", C.pointer(result), C.pointer(client))
    op.release()
    check("activate per-app capture", result.value)
    return Com(client)


_keep_alive: list = []


def activate_device(ident: str) -> Com:
    dev = enumerator().out(5, "find device", C.c_wchar_p(ident))
    return dev.out(3, "activate device", C.pointer(IID_AUDIO_CLIENT), W.DWORD(23), C.c_void_p())


def initialise(client: Com, flags: int) -> int:
    """Shared mode, half-second buffer, event driven. Returns the event."""
    client.call(
        3, "initialise stream", C.c_int(0), W.DWORD(flags | EVENTS | CONVERT),
        C.c_longlong(TICKS // 2), C.c_longlong(0), C.pointer(PCM16), C.c_void_p(),
    )  # fmt: skip
    event = k32.CreateEventW(None, False, False, None)
    client.call(13, "set stream event", W.HANDLE(event))
    return event


@dataclass
class Packet:
    start: int  # when its first frame was heard, 100 ns QPC
    frames: int
    flags: int
    data: bytes | None  # None: Windows flagged it silent


class Recorder(threading.Thread):
    """Records one source until told to stop. Errors are kept, never raised."""

    def __init__(self, name: str, *, pid: int = 0, device: Device | None = None):
        super().__init__(daemon=True)
        self.source, self.pid, self.device = name, pid, device
        self.packets: list[Packet] = []
        self.errors: list[tuple[int, HResultError]] = []
        self.bad_timestamps = 0
        self.ready, self.halt = threading.Event(), threading.Event()

    def run(self) -> None:
        com_init()
        try:
            if self.device:
                client = activate_device(self.device.id)
                flags = LOOPBACK if self.device.flow == RENDER else 0
            else:
                client, flags = activate_process_loopback(self.pid), LOOPBACK
            event = initialise(client, flags)
            reader = client.out(14, "get capture service", C.pointer(IID_CAPTURE_CLIENT))
            client.call(10, "start stream")
            self.ready.set()
            while not self.halt.is_set():
                k32.WaitForSingleObject(event, 20)
                self.drain(reader)
            client.call(11, "stop stream")
            reader.release()
            client.release()
        except HResultError as error:
            self.errors.append((now(), error))
        finally:
            self.ready.set()

    def drain(self, reader: Com) -> None:
        while True:
            waiting = W.UINT()
            reader.call(5, "next packet size", C.pointer(waiting))
            if not waiting.value:
                return
            data, frames, flags = C.c_void_p(), W.UINT(), W.DWORD()
            position, stamp = C.c_uint64(), C.c_uint64()
            reader.call(
                3, "read packet", C.pointer(data), C.pointer(frames), C.pointer(flags),
                C.pointer(position), C.pointer(stamp),
            )  # fmt: skip
            silent = flags.value & 2 or not data.value
            content = None if silent else C.string_at(data.value or 0, frames.value * 4)
            reader.call(4, "release packet", frames)
            arrived, start = now(), stamp.value
            if flags.value & 4 or abs(arrived - start) > 2 * TICKS:
                self.bad_timestamps += 1
                start = arrived - frames.value * TICKS // RATE
            self.packets.append(Packet(start, frames.value, flags.value, content))


# --------------------------------------------------------------------------- measuring


def dbfs(value: float) -> float | None:
    return round(20 * math.log10(value), 1) if value > 0 else None


def tone_level(left: array, hz: int) -> float | None:
    """Median level of one steady frequency over whole seconds; speech barely moves it."""
    turn = [2 * math.pi * hz * i / RATE for i in range(RATE)]
    cos, sin = [math.cos(t) for t in turn], [math.sin(t) for t in turn]
    levels = []
    for at in range(0, len(left) - RATE + 1, RATE):
        block = left[at : at + RATE]
        level = math.hypot(math.sumprod(block, cos), math.sumprod(block, sin))
        levels.append(level * 2 / RATE / 32768)
    return dbfs(statistics.median(levels)) if levels else None


class Timeline:
    """A source's packets laid out by timestamp, with holes left as silence."""

    def __init__(self, recorder: Recorder, start: int, seconds: float):
        self.recorder, self.start = recorder, start
        self.length = round(seconds * RATE)
        self.samples = array("h", bytes(self.length * 4))
        self.spans: list[tuple[int, int, int]] = []  # first frame, end frame, flags
        end = None
        for packet in recorder.packets:
            at = round((packet.start - start) * RATE / TICKS)
            if end is not None and at - end <= GAP_FRAMES:
                at = end  # timestamp jitter, not a hole
            end = at + packet.frames
            first, last = max(at, 0), min(end, self.length)
            if first >= last:
                continue
            self.spans.append((first, last, packet.flags))
            if packet.data:
                block = array("h", packet.data[(first - at) * 4 : (last - at) * 4])
                self.samples[first * 2 : last * 2] = block

    def levels(self, first: int, last: int) -> dict:
        part = self.samples[first * 2 : last * 2]
        peak = max(max(part), -min(part)) / 32768
        rms = math.sqrt(math.sumprod(part, part) / len(part)) / 32768
        return {"peak_dbfs": dbfs(peak), "rms_dbfs": dbfs(rms)}

    def measure(self, begin: float, end: float, trim: tuple[float, float], tones: list[int]):
        first, last = round(begin * RATE), round(end * RATE)
        inside = [s for s in self.spans if first <= s[0] < last]
        gaps, at = [], first
        for a, b, _ in [s for s in self.spans if s[1] > first and s[0] < last] + [(last, last, 0)]:
            if a - at > GAP_FRAMES:
                gaps.append((a - at) / RATE * 1000)
            at = max(at, b)
        opened = bool(self.recorder.packets)
        errors = [
            {"stage": e.stage, "hresult": e.code, "name": e.label}
            for t, e in self.recorder.errors
            if not opened or (t - self.start) * RATE / TICKS < last  # it stays broken afterwards
        ]
        a, b = first + round(trim[0] * RATE), last - round(trim[1] * RATE)
        left = self.samples[a * 2 : b * 2 : 2]
        return {
            "whole_phase": self.levels(first, last),
            "settled": self.levels(a, b),
            "tone_dbfs": {str(hz): tone_level(left, hz) for hz in tones},
            "packets": len(inside),
            "silent_flagged_packets": sum(1 for s in inside if s[2] & 2),
            "discontinuity_flags": sum(1 for s in inside if s[2] & 1),
            "gaps": len(gaps),
            "gap_ms_total": round(sum(gaps), 1),
            "gap_ms_longest": round(max(gaps, default=0), 1),
            "errors": errors,
        }

    def save(self, folder: Path) -> None:
        with wave.open(str(folder / f"{self.recorder.source}.wav"), "wb") as f:
            f.setnchannels(2)
            f.setsampwidth(2)
            f.setframerate(RATE)
            f.writeframes(self.samples.tobytes())


def above(level: float | None, limit: float) -> bool:
    return level is not None and level > limit


def system_info() -> dict:
    key = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
        build = winreg.QueryValueEx(k, "CurrentBuildNumber")[0]
        revision = winreg.QueryValueEx(k, "UBR")[0]
    process, native = W.USHORT(), W.USHORT()
    k32.IsWow64Process2(k32.GetCurrentProcess(), C.byref(process), C.byref(native))
    machine = {0xAA64: "arm64", 0x8664: "x64"}.get(native.value, hex(native.value))
    python = {"win-arm64": "arm64", "win-amd64": "x64"}.get(sysconfig.get_platform(), "other")
    return {
        "windows_build": f"{build}.{revision}",
        "machine_arch": machine,
        "python_arch": python,
        "python_emulated": python != machine,
        "python_version": sys.version.split()[0],
    }


def output_paths(label: str, info: dict) -> tuple[Path, Path]:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-{re.sub(r'[^A-Za-z0-9_-]+', '-', label)}-{info['python_arch']}"
    folder = Path(tempfile.gettempdir()) / "meet-scribe-audio-spike" / name
    folder.mkdir(parents=True)
    RESULTS.mkdir(exist_ok=True)
    return folder, RESULTS / f"{name}.json"


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def show(level: float | None) -> str:
    return "  zero" if level is None else f"{level:6.1f}"


# --------------------------------------------------------------------------- the tone process


def tone(args) -> int:
    """Waits for a line on stdin, plays, and stops at the next line or when stdin closes."""
    if args.via_child:  # the sound then comes from a child process, as it does in Teams
        command = [a for a in sys.argv[1:] if a != "--via-child"]
        return subprocess.call([sys.executable, __file__, *command])
    com_init()
    client = activate_device(args.device)
    event = initialise(client, 0)
    size, padding = W.UINT(), W.UINT()
    client.call(4, "buffer size", C.pointer(size))
    writer = client.out(14, "get render service", C.pointer(IID_RENDER_CLIENT))
    peak = 32767 * 10 ** (args.dbfs / 20)
    second = array("h")
    for i in range(RATE):
        second.extend([round(peak * math.sin(2 * math.pi * args.hz * i / RATE))] * 2)
    loop = second.tobytes() * 2  # a whole number of cycles per second, so it repeats cleanly
    if not sys.stdin.readline():
        return 0
    stop = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.readline(), stop.set()), daemon=True).start()
    at, started = 0, False
    while not stop.is_set():
        client.call(6, "buffer padding", C.pointer(padding))
        frames = size.value - padding.value
        if frames:
            data = C.c_void_p()
            writer.call(3, "get render buffer", W.UINT(frames), C.pointer(data))
            C.memmove(data, loop[at * 4 : (at + frames) * 4], frames * 4)
            writer.call(4, "release render buffer", W.UINT(frames), W.DWORD(0))
            at = (at + frames) % RATE
        if not started:
            client.call(10, "start tone")
            started = True
        k32.WaitForSingleObject(event, 50)
    client.call(11, "stop tone")
    return 0


class Tone:
    def __init__(self, device: Device, hz: int, level: float, via_child: bool = False):
        command = [
            sys.executable, __file__, "tone", "--device", device.id, "--hz", str(hz),
            "--dbfs", str(level),
        ]  # fmt: skip
        self.process = subprocess.Popen(
            command + ["--via-child"] * via_child, stdin=subprocess.PIPE, text=True
        )

    def signal(self) -> None:
        """Start it, or stop it if it is playing."""
        if self.process.stdin:
            with contextlib.suppress(OSError):
                self.process.stdin.write("\n")
                self.process.stdin.flush()

    def close(self) -> None:
        if self.process.stdin:
            with contextlib.suppress(OSError):
                self.process.stdin.close()
        self.process.wait(10)


# --------------------------------------------------------------------------- commands


def selftest(_args) -> int:
    """App A plays from a child process, app B is unrelated. Each capture must hear only its own."""
    a_hz, b_hz, part = 1000, 1700, 5
    output = next((d for d in devices() if d.flow == RENDER and "console" in d.roles), None)
    if not output:
        print("There is no default output device.")
        return 1
    info = system_info()
    folder, result_path = output_paths("selftest", info)
    print(f"Python {info['python_arch']} on {info['machine_arch']} Windows {info['windows_build']}")
    print(f"Playing two quiet tones for {part * 3} seconds on: {output}")
    a, b = Tone(output, a_hz, -30, via_child=True), Tone(output, b_hz, -30)
    recorders = [
        Recorder("app_a", pid=a.process.pid),
        Recorder("app_b", pid=b.process.pid),
        Recorder("device", device=output),
    ]
    try:
        time.sleep(1.5)  # let both processes and A's child start
        for r in recorders:
            r.start()
        for r in recorders:
            r.ready.wait(10)
        start = now()
        a.signal()
        time.sleep(part)
        b.signal()
        time.sleep(part)
        a.signal()
        time.sleep(part)
    finally:
        a.close()
        b.close()
        for r in recorders:
            r.halt.set()
        for r in recorders:
            r.join(5)

    lines = {r.source: Timeline(r, start, part * 3) for r in recorders}
    expected = {  # segment: which tones each source must hear
        "only_a": {"app_a": {a_hz}, "app_b": set(), "device": {a_hz}},
        "both": {"app_a": {a_hz}, "app_b": {b_hz}, "device": {a_hz, b_hz}},
        "only_b": {"app_a": set(), "app_b": {b_hz}, "device": {b_hz}},
    }
    segments, passed = {}, True
    print(f"\n{'segment':8} {'source':7} {a_hz:>5} Hz {b_hz:>5} Hz  packets  gaps  result")
    for i, (segment, wants) in enumerate(expected.items()):
        segments[segment] = {}
        for source, want in wants.items():
            m = lines[source].measure(i * part, (i + 1) * part, (1.0, 0.5), [a_hz, b_hz])
            levels = {hz: m["tone_dbfs"][str(hz)] for hz in (a_hz, b_hz)}
            ok = not m["errors"] and all(
                above(level, -45) if hz in want else not above(level, -75)
                for hz, level in levels.items()
            )
            m["passed"] = ok
            passed = passed and ok
            segments[segment][source] = m
            print(
                f"{segment:8} {source:7} {show(levels[a_hz]):>8} {show(levels[b_hz]):>8} "
                f"{m['packets']:8} {m['gaps']:5}  {'ok' if ok else 'WRONG'}"
            )
            for e in m["errors"]:
                print(f"         {e['stage']}: {e['hresult']} {e['name']}")
    for line in lines.values():
        line.save(folder)
    result = {
        "kind": "selftest",
        "system": info,
        "device": output.describe(),
        "passed": passed,
        "bad_timestamps": {r.source: r.bad_timestamps for r in recorders},
        "segments": segments,
    }
    write_json(result_path, result)
    print(f"\nIsolation self-test: {'PASSED' if passed else 'FAILED'}")
    print(f"WAV files: {folder}\nNumbers:   {result_path}")
    return 0 if passed else 1


def list_apps(_args) -> int:
    procs = Processes()
    apps: dict[tuple[str, int], list[Session]] = {}
    for s in sessions(devices()):
        if s.active:
            apps.setdefault(procs.app_root(s.pid), []).append(s)
    if not apps:
        print("No app has an active audio session.")
    for (kind, root), found in apps.items():
        print(f"\n{procs.name(root)} ({root}){'' if kind == 'other' else f'  = --app {kind}'}")
        for s in found:
            print(f"   {FLOWS[s.device.flow]:10} {s.device}  via {procs.name(s.pid)} ({s.pid})")
        if root:
            print("   process tree:")
            procs.show(root, {s.pid for s in found})
    return 0


@dataclass
class Target:
    root: int
    tree: set[int]
    names: dict[str, int]
    owners: dict[str, list[str]]
    devices: dict[int, Device] = field(default_factory=dict)
    others: dict[int, list[dict]] = field(default_factory=dict)


def find_target(app: str, pid: int | None) -> Target | str:
    """The app to record and the devices it has open now, or why there is none."""
    procs = Processes()
    active = [s for s in sessions(devices()) if s.active and s.pid]
    if pid:
        roots = {pid} if pid in procs.names else set()
    else:
        owners = [(procs.app_root(s.pid), s.device.flow) for s in active]
        wanted = {root for (kind, root), _ in owners if kind == app}
        both = {r for r in wanted if {f for (_, x), f in owners if x == r} == {RENDER, CAPTURE}}
        roots = both or wanted
    if not roots:
        return f"No {app} process has an active audio session. Join the meeting first."
    if len(roots) > 1:
        options = ", ".join(f"{procs.name(r)} ({r})" for r in sorted(roots))
        return f"More than one match: {options}. Add --pid with the right number."
    root = roots.pop()
    tree = set(procs.tree(root))
    mine = [s for s in active if s.pid in tree]
    target = Target(
        root, tree, dict(Counter(procs.name(p) for p in tree)),
        {f: sorted({procs.name(s.pid) for s in mine if s.device.flow == i})
         for i, f in enumerate(FLOWS)},
    )  # fmt: skip
    loudest: dict[tuple[int, str], float] = {}
    for _ in range(20):  # if the app has several devices open, take the one with sound
        for s in mine:
            key = (s.device.flow, s.device.id)
            with contextlib.suppress(HResultError):
                loudest[key] = max(loudest.get(key, 0), s.level())
        time.sleep(0.05)
    for flow, name in enumerate(FLOWS):
        choices = {s.device.id: s.device for s in mine if s.device.flow == flow}
        if not choices:
            return f"The app has no active {name}. Join the meeting, unmute, and try again."
        ranked = sorted(choices.values(), key=lambda d: loudest.get((flow, d.id), 0), reverse=True)
        target.devices[flow] = ranked[0]
        target.others[flow] = [d.describe() for d in ranked[1:]]
    return target


class Watcher(threading.Thread):
    """Reads the app's own Windows volume meter: independent proof of whether it made sound."""

    def __init__(self, target: Target):
        super().__init__(daemon=True)
        self.target, self.halt = target, threading.Event()
        self.levels: list[tuple[int, float]] = []
        self.other_apps: list[tuple[int, set[str]]] = []
        self.moved: list[int] = []
        self.failure: str | None = None

    def run(self) -> None:
        com_init()
        try:
            self.watch()
        except HResultError as error:
            self.failure = str(error)

    def watch(self) -> None:
        output = self.target.devices[RENDER].id
        devs = [d for d in devices() if d.flow == RENDER]
        while not self.halt.is_set():
            procs = Processes()
            tree = set(procs.tree(self.target.root))
            active = [s for s in sessions(devs) if s.active]
            mine = [s for s in active if s.pid in tree]
            here = {procs.name(s.pid) for s in active if s.device.id == output} - {
                procs.name(s.pid) for s in mine
            }
            self.other_apps.append((now(), here))
            if mine and output not in {s.device.id for s in mine}:
                self.moved.append(now())
            for _ in range(20):
                with contextlib.suppress(HResultError):
                    self.levels.append((now(), max((s.level() for s in mine), default=0.0)))
                if self.halt.wait(0.05):
                    return


PHASES = (
    ("silence_start", "EVERYONE SILENT", "Nobody speaks."),
    ("remote_only", "REMOTE SPEECH ONLY", "The other person talks. You stay quiet."),
    ("me_only", "ONLY YOU TALK", "You talk. The other person stays quiet."),
    ("remote_and_tone", "REMOTE SPEECH + TONE", "The other person talks. A tone plays here."),
    ("silence_end", "EVERYONE SILENT", "Nobody speaks."),
)


def judge(name: str, sources: dict, meter: float | None) -> list[str]:
    app, device = sources["per_app"], sources["device"]
    app_peak, device_peak = app["settled"]["peak_dbfs"], device["settled"]["peak_dbfs"]
    app_heard = above(app_peak, SOUND_DBFS)
    notes = [
        f"ERROR: {source} {e['stage']} {e['hresult']} {e['name']}"
        for source, m in sources.items()
        for e in m["errors"]
    ]
    if not above(app_peak, SILENT_DBFS) and above(device_peak, SOUND_DBFS):
        cause = (
            "Windows' meter shows the app was playing"
            if above(meter, SOUND_DBFS)
            else "Windows' meter shows no sound from the app, so another app may be the source"
        )
        notes.append(f"FAIL: per-app capture was silent while the device had sound ({cause})")
    if name in ("remote_only", "remote_and_tone"):
        if app_heard:
            notes.append("OK: per-app capture heard the app")
        elif not above(device_peak, SOUND_DBFS):
            notes.append("INCONCLUSIVE: the device had no sound either; did anyone speak?")
        elif above(app_peak, SILENT_DBFS):
            notes.append("UNCLEAR: per-app capture was very quiet")
    if name == "remote_and_tone":
        app_tone, device_tone = app["tone_dbfs"][str(TONE_HZ)], device["tone_dbfs"][str(TONE_HZ)]
        if not above(device_tone, SOUND_DBFS):
            notes.append("INCONCLUSIVE: the device capture did not hear the tone")
        elif app_tone is not None and app_tone > (device_tone or 0) - 25:
            notes.append("FAIL: the other app's tone leaked into the per-app capture")
        elif app_heard:
            notes.append("OK: the other app's tone was kept out")
        else:
            notes.append("INCONCLUSIVE: no tone in the per-app capture, but no app sound either")
    return notes


def guide(start: int, length: int, tone_process: Tone) -> None:
    for i, (name, title, text) in enumerate(PHASES):
        print(f"\n\n=== {i + 1}/{len(PHASES)}  {title} ===\n    {text}")
        end = start + (i + 1) * length * TICKS
        if name == "remote_and_tone":
            tone_process.signal()
        while (left := (end - now()) / TICKS) > 0:
            upcoming = PHASES[i + 1][1] if i + 1 < len(PHASES) else "finished"
            hint = f"next: {upcoming}" if left <= 5 else ""
            print(f"\r    {math.ceil(left):2d} s left  {hint:<40}", end="", flush=True)
            time.sleep(min(0.2, left))
        if name == "remote_and_tone":
            tone_process.signal()
    print("\n")


def run(args) -> int:
    target = find_target(args.app, args.pid)
    if isinstance(target, str):
        print(target)
        return 1
    output, microphone = target.devices[RENDER], target.devices[CAPTURE]
    info = system_info()
    length = args.phase_seconds
    print(f"Python {info['python_arch']} on {info['machine_arch']} Windows {info['windows_build']}")
    print(f"App:        {', '.join(f'{n} x{c}' for n, c in target.names.items())}")
    print(f"Output:     {output}\nMicrophone: {microphone}")
    print("\nThe five phases follow each other without a break:")
    for i, (_, title, text) in enumerate(PHASES):
        print(f"  {i * length:3d}-{(i + 1) * length:<3d} s  {title}: {text}")
    print("\nBe unmuted in the meeting. This records the meeting and your microphone.")
    input("Press Enter to start (Ctrl+C to cancel)... ")

    folder, result_path = output_paths(f"{args.app}-{args.label}", info)
    recorders = [
        Recorder("per_app", pid=target.root),
        Recorder("device", device=output),
        Recorder("microphone", device=microphone),
    ]
    watcher = Watcher(target)
    other = Tone(output, TONE_HZ, -25)
    try:
        for thread in (*recorders, watcher):
            thread.start()
        for r in recorders:
            r.ready.wait(10)
        for i in (3, 2, 1):
            print(f"\rStarting in {i}...", end="", flush=True)
            time.sleep(1)
        start = now()
        guide(start, length, other)
        time.sleep(0.3)  # let the last packets arrive
    finally:
        other.close()
        for thread in (*recorders, watcher):
            thread.halt.set()
        for thread in (*recorders, watcher):
            thread.join(5)

    print("Measuring...")
    lines = {r.source: Timeline(r, start, length * len(PHASES)) for r in recorders}
    trim = (min(3.0, length / 4), 0.5)  # people need a moment to react
    phases = {}
    for i, (name, title, _) in enumerate(PHASES):
        begin, end = i * length, (i + 1) * length
        lo = start + round((begin + trim[0]) * TICKS)
        hi = start + round((end - trim[1]) * TICKS)
        sources = {s: line.measure(begin, end, trim, [TONE_HZ]) for s, line in lines.items()}
        meter = dbfs(max((v for t, v in watcher.levels if lo <= t < hi), default=0.0))
        phases[name] = {
            "sources": sources,
            "app_meter_peak_dbfs": meter,
            "other_apps_on_device": sorted(
                set().union(*(names for t, names in watcher.other_apps if lo <= t < hi))
            ),
            "app_left_the_recorded_output": any(lo <= t < hi for t in watcher.moved),
            "findings": judge(name, sources, meter),
        }
        print(f"\n{i + 1}. {title}   (the app's own meter: {show(meter).strip()} dBFS)")
        for source, m in sources.items():
            print(
                f"   {source:11} peak {show(m['settled']['peak_dbfs'])}  "
                f"rms {show(m['settled']['rms_dbfs'])}  packets {m['packets']:5}  "
                f"gaps {m['gaps']} ({m['gap_ms_total'] / 1000:.1f} s)"
            )
        for note in phases[name]["findings"]:
            print(f"   {note}")
    for line in lines.values():
        line.save(folder)
    result = {
        "kind": "run",
        "app": args.app,
        "label": args.label,
        "system": info,
        "phase_seconds": length,
        "settled_window": {"skip_first_s": trim[0], "skip_last_s": trim[1]},
        "processes": target.names,
        "session_owners": target.owners,
        "recorded_devices": {FLOWS[f]: d.describe() for f, d in target.devices.items()},
        "other_devices_app_had_open": {FLOWS[f]: d for f, d in target.others.items()},
        "all_devices": [d.describe() for d in devices()],
        "bad_timestamps": {r.source: r.bad_timestamps for r in recorders},
        "meter_error": watcher.failure,
        "phases": phases,
    }
    write_json(result_path, result)
    print(f"\nWAV files: {folder}\nNumbers:   {result_path}")
    return 0


def main() -> int:
    if isinstance(sys.stdout, __import__("io").TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(required=True)
    commands.add_parser("list").set_defaults(go=list_apps)
    commands.add_parser("selftest").set_defaults(go=selftest)
    p = commands.add_parser("run")
    p.add_argument("--app", choices=("teams", "browser"), required=True)
    p.add_argument("--label", required=True, help="a short name for this run; do not use names")
    p.add_argument("--pid", type=int, help="top process, when several browsers are in use")
    p.add_argument("--phase-seconds", type=int, default=20)
    p.set_defaults(go=run)
    p = commands.add_parser("tone", help="used by the other commands")
    p.add_argument("--device", required=True)
    p.add_argument("--hz", type=int, required=True)
    p.add_argument("--dbfs", type=float, required=True)
    p.add_argument("--via-child", action="store_true")
    p.set_defaults(go=tone)
    args = parser.parse_args()
    com_init()
    try:
        return args.go(args)
    except HResultError as error:
        print(f"Windows audio error: {error}")
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
