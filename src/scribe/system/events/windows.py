"""Windows wake and network watchers (calendar-sync: Wake on Windows, Network returns).

Each watcher takes a small backend `Protocol` over the OS calls, so tests inject a fake and run
on any OS. The real `ctypes` backends exist only under `sys.platform == "win32"` and are built
when `start` is called, never at import or construction.

Nothing here logs message contents, handles or OS error text: only exception type names.
"""

import contextlib
import logging
import sys
import threading
from collections.abc import Callable
from typing import Protocol

from scribe.core.ports import WatcherUnavailable

log = logging.getLogger(__name__)

WM_POWERBROADCAST = 0x0218
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
_RESUME_EVENTS = frozenset({PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND})

START_TIMEOUT_S = 5.0
STOP_TIMEOUT_S = 5.0
NETWORK_SETTLE_S = 2.0


class PowerApi(Protocol):
    """The calls behind a message-only window. `open`, `run` and `close` all run on the
    watcher's loop thread (a window belongs to the thread that created it); `quit` may be
    called from any thread."""

    def open(self, on_message: Callable[[int, int], None]) -> None:
        """Create the window. `on_message(message, wparam)` is called from `run`."""
        ...

    def run(self) -> None:
        """Pump messages until `quit`."""
        ...

    def quit(self) -> None:
        """Make `run` return. Safe from any thread."""
        ...

    def close(self) -> None:
        """Destroy the window (after `open`, even if `run` never ran)."""
        ...


class NetworkApi(Protocol):
    def register(self, on_change: Callable[[], None]) -> object:
        """Start change notifications, without the initial one. The returned registration
        must be kept referenced until `unregister` (it holds the OS callback)."""
        ...

    def unregister(self, registration: object) -> None: ...


class _Timer(Protocol):
    def start(self) -> None: ...
    def cancel(self) -> None: ...


TimerFactory = Callable[[float, Callable[[], None]], _Timer]


def _thread_timer(delay: float, fn: Callable[[], None]) -> _Timer:
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    return timer


class WindowsPowerWatcher:
    """Calls `on_event` on resume from sleep or hibernation (`WM_POWERBROADCAST`)."""

    def __init__(self, api: PowerApi | None = None) -> None:
        self._api = api
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._active: PowerApi | None = None

    def start(self, on_event: Callable[[], None]) -> None:
        with self._lock:
            if self._thread is not None:
                return
            api = self._api or _default_power_api()
            ready = threading.Event()
            failure: list[Exception] = []
            abandoned = threading.Event()
            thread = threading.Thread(
                target=self._loop,
                args=(api, on_event, ready, failure, abandoned),
                name="scribe-power-watcher",
                daemon=True,
            )
            thread.start()
            if not ready.wait(START_TIMEOUT_S):
                abandoned.set()  # the loop thread closes itself if it ever gets there
                log.warning("The wake watcher did not start in time")
                raise WatcherUnavailable("Wake events could not be watched")
            if failure:
                thread.join(STOP_TIMEOUT_S)
                log.warning("The wake watcher could not start: %s", type(failure[0]).__name__)
                raise WatcherUnavailable("Wake events could not be watched")
            self._thread = thread
            self._active = api

    def stop(self) -> None:
        with self._lock:
            thread, self._thread = self._thread, None
            api, self._active = self._active, None
        if thread is None or api is None:
            return
        try:
            api.quit()
        except Exception as exc:
            log.warning("Stopping the wake watcher failed: %s", type(exc).__name__)
        if thread is not threading.current_thread():
            thread.join(STOP_TIMEOUT_S)

    @staticmethod
    def _loop(
        api: PowerApi,
        on_event: Callable[[], None],
        ready: threading.Event,
        failure: list[Exception],
        abandoned: threading.Event,
    ) -> None:
        def on_message(message: int, wparam: int) -> None:
            if message != WM_POWERBROADCAST or wparam not in _RESUME_EVENTS:
                return
            try:
                on_event()
            except Exception as exc:  # the loop must survive a failing callback
                log.warning("A wake callback failed: %s", type(exc).__name__)

        try:
            api.open(on_message)
        except Exception as exc:
            failure.append(exc)
            ready.set()
            return
        ready.set()
        try:
            if not abandoned.is_set():
                api.run()
        except Exception as exc:
            log.warning("The wake loop stopped: %s", type(exc).__name__)
        finally:
            try:
                api.close()
            except Exception as exc:
                log.warning("Closing the wake window failed: %s", type(exc).__name__)


class WindowsNetworkWatcher:
    """Calls `on_event` once per burst of network interface changes.

    Windows reports one change per address, route or adapter, usually several at once. Each
    notification re-arms a settle timer (default 2 s); `on_event` runs when the burst has been
    quiet that long (trailing edge). The 30 s debounce in `SystemEvents` is separate and
    downstream. A never-ending stream would postpone the event; real streams end.
    """

    def __init__(
        self,
        api: NetworkApi | None = None,
        *,
        settle_s: float = NETWORK_SETTLE_S,
        timer_factory: TimerFactory = _thread_timer,
    ) -> None:
        self._api = api
        self._settle_s = settle_s
        self._timer_factory = timer_factory
        self._lock = threading.Lock()
        self._on_event: Callable[[], None] | None = None
        self._active: NetworkApi | None = None
        self._registration: object | None = None
        self._pending: tuple[object, _Timer] | None = None

    def start(self, on_event: Callable[[], None]) -> None:
        with self._lock:
            if self._active is not None:
                return
            api = self._api or _default_network_api()
            self._on_event = on_event
            try:
                self._registration = api.register(self._changed)
            except Exception as exc:
                self._on_event = None
                log.warning("The network watcher could not start: %s", type(exc).__name__)
                raise WatcherUnavailable("Network changes could not be watched") from None
            self._active = api

    def stop(self) -> None:
        with self._lock:
            api, self._active = self._active, None
            registration, self._registration = self._registration, None
            pending, self._pending = self._pending, None
            self._on_event = None
        if pending is not None:
            pending[1].cancel()
        if api is not None and registration is not None:
            try:
                api.unregister(registration)
            except Exception as exc:
                log.warning("Stopping the network watcher failed: %s", type(exc).__name__)

    def _changed(self) -> None:
        token = object()
        with self._lock:
            if self._active is None:
                return
            timer = self._timer_factory(self._settle_s, lambda: self._settled(token))
            previous, self._pending = self._pending, (token, timer)
        if previous is not None:
            previous[1].cancel()
        timer.start()

    def _settled(self, token: object) -> None:
        with self._lock:
            if self._pending is None or self._pending[0] is not token:
                return
            self._pending = None
            on_event = self._on_event
        if on_event is None:
            return
        try:
            on_event()
        except Exception as exc:
            log.warning("A network callback failed: %s", type(exc).__name__)


def _default_power_api() -> PowerApi:
    if sys.platform != "win32":
        raise WatcherUnavailable("Wake events are only watched on Windows here")
    return _Win32PowerApi()


def _default_network_api() -> NetworkApi:
    if sys.platform != "win32":
        raise WatcherUnavailable("Network changes are only watched on Windows here")
    return _Win32NetworkApi()


if sys.platform == "win32":
    # The real binding: small and mechanical. It is only type-checked and run on Windows
    # (pyright treats this block as unreachable elsewhere); tested by hand in the hardware check.
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)

    _LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )
    _HWND_MESSAGE = -3
    _WM_QUIT = 0x0012
    _AF_UNSPEC = 0
    _MIB_INITIAL_NOTIFICATION = 3

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HANDLE),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HANDLE),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    _user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.DefWindowProcW.restype = _LRESULT
    _user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    _user32.RegisterClassW.restype = wintypes.ATOM
    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.UnregisterClassW.restype = wintypes.BOOL
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HANDLE,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.GetMessageW.restype = wintypes.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = _LRESULT
    _user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.PostThreadMessageW.restype = wintypes.BOOL
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    class _Win32PowerApi:
        def __init__(self) -> None:
            self._class_name = f"ScribePowerWatcher{id(self)}"
            self._hinstance = _kernel32.GetModuleHandleW(None)
            self._hwnd: int | None = None
            self._registered = False
            self._thread_id = 0
            self._on_message: Callable[[int, int], None] | None = None
            # Kept referenced for the window's lifetime: a collected callback crashes the process.
            self._wndproc = _WNDPROC(self._window_proc)

        def _window_proc(self, hwnd: int, message: int, wparam: int, lparam: int) -> int:
            if message == WM_POWERBROADCAST:
                on_message = self._on_message
                if on_message is not None:
                    with contextlib.suppress(Exception):  # nothing may cross into Windows
                        on_message(message, wparam)
                return 1  # TRUE: the request is granted
            return _user32.DefWindowProcW(hwnd, message, wparam, lparam)

        def open(self, on_message: Callable[[int, int], None]) -> None:
            self._on_message = on_message
            self._thread_id = _kernel32.GetCurrentThreadId()
            wndclass = _WNDCLASSW()
            wndclass.lpfnWndProc = self._wndproc
            wndclass.hInstance = self._hinstance
            wndclass.lpszClassName = self._class_name
            if not _user32.RegisterClassW(ctypes.byref(wndclass)):
                raise ctypes.WinError(ctypes.get_last_error())
            self._registered = True
            hwnd = _user32.CreateWindowExW(
                0, self._class_name, "ScribePower", 0, 0, 0, 0, 0,
                _HWND_MESSAGE, None, self._hinstance, None,
            )  # fmt: skip
            if not hwnd:
                error = ctypes.get_last_error()
                self.close()
                raise ctypes.WinError(error)
            self._hwnd = hwnd

        def run(self) -> None:
            msg = wintypes.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.DispatchMessageW(ctypes.byref(msg))

        def quit(self) -> None:
            _user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)

        def close(self) -> None:
            if self._hwnd is not None:
                _user32.DestroyWindow(self._hwnd)
                self._hwnd = None
            if self._registered:
                _user32.UnregisterClassW(self._class_name, self._hinstance)
                self._registered = False

    _CHANGE_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)
    _iphlpapi.NotifyIpInterfaceChange.argtypes = [
        wintypes.USHORT,
        _CHANGE_CALLBACK,
        ctypes.c_void_p,
        wintypes.BOOLEAN,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _iphlpapi.NotifyIpInterfaceChange.restype = wintypes.DWORD
    _iphlpapi.CancelMipChangeNotify.argtypes = [wintypes.HANDLE]
    _iphlpapi.CancelMipChangeNotify.restype = wintypes.DWORD

    class _Registration:
        """Holds the OS handle and the callback that must outlive the registration."""

        def __init__(self, callback: object) -> None:
            self.callback = callback
            self.handle = wintypes.HANDLE()

    class _Win32NetworkApi:
        def register(self, on_change: Callable[[], None]) -> object:
            def changed(context: int | None, row: int | None, notification: int) -> None:
                if notification == _MIB_INITIAL_NOTIFICATION:
                    return
                with contextlib.suppress(Exception):  # nothing may cross into Windows
                    on_change()

            registration = _Registration(_CHANGE_CALLBACK(changed))
            status = _iphlpapi.NotifyIpInterfaceChange(
                _AF_UNSPEC,
                registration.callback,
                None,
                False,  # InitialNotification: no event for the current state
                ctypes.byref(registration.handle),
            )
            if status != 0:
                raise OSError(status, "NotifyIpInterfaceChange failed")
            return registration

        def unregister(self, registration: object) -> None:
            assert isinstance(registration, _Registration)
            _iphlpapi.CancelMipChangeNotify(registration.handle)
else:

    class _Win32PowerApi:  # never used off Windows; keeps the names defined
        def __init__(self) -> None:
            raise WatcherUnavailable("Wake events are only watched on Windows here")

    class _Win32NetworkApi:
        def __init__(self) -> None:
            raise WatcherUnavailable("Network changes are only watched on Windows here")
