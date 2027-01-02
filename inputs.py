"""Keyboard handling while the bot flies: keep keys away from the game, and open its radio window.

The lock works only while the game's window is in front, so every other program (and Ctrl+C in the
bot's own window) behaves as usual. It never stores or reports which keys are pressed.
Windows drops the lock by itself when this program ends, however it ends.
"""
import ctypes
import threading
import time
from ctypes import wintypes as w

from screen import game_window

user, kernel = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32")
ULONG_PTR = ctypes.c_size_t
VK_TAB, VK_ESCAPE, VK_Q = 0x09, 0x1B, 0x51
VK_RADIO = 0xDC         # the backslash key: the game's own key for its radio window
CTRL, ALT, WIN = (0x11, 0xA2, 0xA3), (0x12, 0xA4, 0xA5), (0x5B, 0x5C)
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_QUIT = 0x100, 0x101, 0x104, 0x12
INJECTED = 0x10


class KeyInfo(ctypes.Structure):
    _fields_ = [("vk", w.DWORD), ("scan", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ULONG_PTR)]


class KeyInput(ctypes.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ULONG_PTR)]


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ULONG_PTR)]


class Input(ctypes.Structure):
    class Either(ctypes.Union):
        _fields_ = [("ki", KeyInput), ("mi", MouseInput), ("size", ctypes.c_byte * 32)]
    _fields_ = [("type", w.DWORD), ("u", Either)]


class LastInput(ctypes.Structure):
    _fields_ = [("size", w.UINT), ("time", w.DWORD)]


HookProc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, w.WPARAM, w.LPARAM)
user.SetWindowsHookExW.restype, user.SetWindowsHookExW.argtypes = w.HHOOK, [ctypes.c_int, HookProc, w.HINSTANCE, w.DWORD]
user.CallNextHookEx.restype = ctypes.c_ssize_t
user.CallNextHookEx.argtypes = [w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM]
user.UnhookWindowsHookEx.argtypes = [w.HHOOK]
user.GetForegroundWindow.restype = w.HWND
user.GetAsyncKeyState.restype = ctypes.c_short
user.SetForegroundWindow.argtypes = [w.HWND]
kernel.GetTickCount.restype = w.DWORD
user.SendInput.argtypes = [w.UINT, ctypes.c_void_p, ctypes.c_int]
kernel.GetModuleHandleW.restype, kernel.GetModuleHandleW.argtypes = w.HMODULE, [w.LPCWSTR]


def game_in_front():
    hwnd = game_window()
    return bool(hwnd) and user.GetForegroundWindow() == hwnd


class KeyboardLock:
    """Ctrl+Alt+Q inside the game asks the bot to let go."""

    def __init__(self):
        self.wants_out = False
        self.active = False
        self._game = None
        self._thread_id = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(3)

    def blocks(self, vk, injected, ctrl, alt):
        """Whether to keep this key from the game."""
        if injected:                                    # our own key
            return False
        if vk in ALT + WIN + CTRL or vk == VK_ESCAPE:   # leaving the game and its pause menu stay possible
            return False
        if vk == VK_TAB and alt:
            return False
        if vk == VK_Q and ctrl and alt:
            self.wants_out = True
        return True

    def _run(self):
        def hook(code, message, address):
            if code == 0 and self._game and user.GetForegroundWindow() == self._game:
                key = ctypes.cast(address, ctypes.POINTER(KeyInfo))[0]
                down = lambda vk: user.GetAsyncKeyState(vk) < 0
                if message in (WM_KEYDOWN, WM_SYSKEYDOWN) and self.blocks(
                        key.vk, bool(key.flags & INJECTED), down(CTRL[0]), down(ALT[0])):
                    return 1        # key releases always pass, so nothing gets stuck down
            return user.CallNextHookEx(None, code, message, address)

        self._hook = HookProc(hook)
        self._game = game_window()
        self._thread_id = kernel.GetCurrentThreadId()
        handle = user.SetWindowsHookExW(13, self._hook, kernel.GetModuleHandleW(None), 0)
        self.active = bool(handle)
        self._ready.set()
        if not handle:
            return
        message = w.MSG()
        while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            pass
        user.UnhookWindowsHookEx(handle)
        self.active = False

    def close(self):
        if self.active:
            user.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(2)


def to_front(hwnd, wait=1.0):
    """Put a window in front. Windows refuses this to a program in the background unless that program
    made the last input, so first send an empty mouse input: it moves and clicks nothing."""
    nothing = Input(type=0)
    user.SendInput(1, ctypes.byref(nothing), ctypes.sizeof(Input))
    user.SetForegroundWindow(hwnd)
    end = time.monotonic() + wait
    while user.GetForegroundWindow() != hwnd and time.monotonic() < end:
        time.sleep(0.02)
    return user.GetForegroundWindow() == hwnd


def bring_game_forward():
    hwnd = game_window()
    return bool(hwnd) and (game_in_front() or to_front(hwnd))


def quiet_for():
    """Seconds since anyone last touched the keyboard or mouse."""
    last = LastInput(size=ctypes.sizeof(LastInput))
    user.GetLastInputInfo(ctypes.byref(last))
    return ((kernel.GetTickCount() - last.time) & 0xFFFFFFFF) / 1000.0


def _type(vk):
    scan = user.MapVirtualKeyW(vk, 0)
    for flags in (0, 2):        # down, up
        key = Input(type=1)
        key.u.ki = KeyInput(vk=vk, scan=scan, flags=flags)
        user.SendInput(1, ctypes.byref(key), ctypes.sizeof(Input))
        time.sleep(0.1)


def _chord(*vks):
    """Hold the keys one after the other, then let them go in the opposite order."""
    for flags, order in ((0, vks), (2, vks[::-1])):
        for vk in order:
            key = Input(type=1)
            key.u.ki = KeyInput(vk=vk, scan=user.MapVirtualKeyW(vk, 0), flags=flags)
            user.SendInput(1, ctypes.byref(key), ctypes.sizeof(Input))
            time.sleep(0.1)


def in_or_out():
    """Shift+C in the game, and only there: from walking around outside into the cockpit, or back. True if it was pressed."""
    before = user.GetForegroundWindow()
    if not bring_game_forward():
        return False
    time.sleep(0.5)
    done = game_in_front()
    if done:
        _chord(0x10, 0x43)
    if before and before != game_window() and game_in_front():
        time.sleep(0.1)
        to_front(before)
    return done


def _mouse(flags, dx=0, dy=0):
    event = Input(type=0)
    event.u.mi = MouseInput(dx=dx, dy=dy, flags=flags)
    user.SendInput(1, ctypes.byref(event), ctypes.sizeof(Input))


def _on_screen(hwnd, x, y):
    spot = w.POINT(int(x), int(y))
    user.ClientToScreen(hwnd, ctypes.byref(spot))
    return spot


def _reachable(hwnd, spot):
    """Would a click there reach the game, and not something in front of it?"""
    user.WindowFromPoint.argtypes, user.WindowFromPoint.restype = [w.POINT], w.HWND
    return user.WindowFromPoint(spot) == hwnd


def click_game(x, y):
    """Click one point of the game's window, and only there; then put the pointer and the front window back. True if it clicked."""
    hwnd, before, home = game_window(), user.GetForegroundWindow(), w.POINT()
    user.GetCursorPos(ctypes.byref(home))
    if not hwnd or not bring_game_forward():
        return False
    time.sleep(0.5)             # s for the game to notice that it is in front
    spot = _on_screen(hwnd, x, y)
    if not _reachable(hwnd, spot):      # a window on the desktop, with the taskbar over its lowest buttons
        _chord(0x12, 0x0D)              # ALT + Enter: back to full screen
        time.sleep(3.0)
        spot = _on_screen(hwnd, x, y)
        if not _reachable(hwnd, spot):
            return False
    user.SetCursorPos(spot.x, spot.y)
    for step in (1, -1):        # the game lights a button up only when the pointer really moves
        _mouse(0x0001, step, 0)
        time.sleep(0.15)
    done = game_in_front()      # look again right before clicking
    if done:
        for flags in (0x0002, 0x0004):      # left button down, up
            user.SetCursorPos(spot.x, spot.y)       # someone may be moving the mouse just now
            _mouse(flags)
            time.sleep(0.12)
    user.SetCursorPos(home.x, home.y)
    if before and before != hwnd and game_in_front():
        time.sleep(0.1)
        to_front(before)
    return done


class GameKey:
    """Press one key in the game, and only there. If another window is in front, show the game for under a
    second and then go back. Works in the background, so the flying never waits for it."""

    SETTLE = 0.5        # s for the game to notice that it has the keyboard

    WITHOUT = "so the key was not pressed"
    HANDS = threading.Lock()    # one key at a time: Enter while ALT is held for a skip takes the game out of full screen

    def __init__(self, vk, log=print):
        self.vk, self.log = vk, log
        self.pressed = 0        # presses that reached the game's window
        self.kept_out = False   # the last one did not
        self._thread = None

    def __call__(self):
        """Returns False if the last press is still under way."""
        if self._thread and self._thread.is_alive():
            return False
        self._thread = threading.Thread(target=self._press, daemon=True)
        self._thread.start()
        return True

    def wait(self, seconds=6.0):
        if self._thread:
            self._thread.join(seconds)

    def _strike(self):
        _type(self.vk)

    def _press(self):
        before = user.GetForegroundWindow()
        if not game_in_front():
            # Let someone who is typing or clicking elsewhere reach a pause, but not for long.
            end = time.monotonic() + 1.2
            while quiet_for() < 0.6 and time.monotonic() < end:
                time.sleep(0.05)
            before = user.GetForegroundWindow()
            if not bring_game_forward():
                self.kept_out = True
                self.log(f"  bot: Windows kept the game in the background, {self.WITHOUT}; click the game window")
                return
            time.sleep(self.SETTLE)
        with GameKey.HANDS:
            if game_in_front():     # look again right before typing
                self._strike()
                self.pressed += 1
        if before and before != game_window() and game_in_front():
            time.sleep(0.1)
            to_front(before)


class RadioKey(GameKey):
    """The key of the game's radio window."""
    WITHOUT = "so its radio window stays closed"

    def __init__(self, log=print):
        super().__init__(VK_RADIO, log)


class SkipKey(GameKey):
    """The Career's "Hold ALT + N to skip to ...". It has to be held; held longer than needed it could skip twice."""
    WITHOUT = "so nothing was skipped"
    HOLD = 5.0
    KEY, WITH = 0x4E, (0x12,)

    def __init__(self, log=print):
        super().__init__(self.KEY, log)

    def _strike(self):
        def key(vk, flags):
            k = Input(type=1)
            k.u.ki = KeyInput(vk=vk, scan=user.MapVirtualKeyW(vk, 0), flags=flags)
            user.SendInput(1, ctypes.byref(k), ctypes.sizeof(Input))
        try:
            for vk in self.WITH:
                key(vk, 0)
            time.sleep(0.15)
            end = time.monotonic() + self.HOLD
            while time.monotonic() < end and game_in_front():
                key(self.vk, 0)             # held down, as a hand would
                time.sleep(0.05)
        finally:
            key(self.vk, 2)
            time.sleep(0.1)
            for vk in self.WITH:
                key(vk, 2)


class ShutdownKey(SkipKey):
    """The Career's last step, "Hold CTRL + SHIFT + E to complete shutdown procedure"."""
    WITHOUT = "so the shutdown was not done"
    KEY, WITH = 0x45, (0x11, 0x10)
