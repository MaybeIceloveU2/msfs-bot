"""Read text from the simulator's window. Everything stays on this PC: Windows' own OCR, no network.

Only the game's window is captured, even when other windows cover it.
"""
import ctypes
import json
import os
import re
import struct
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes as w

TITLE = "Microsoft Flight Simulator 2024"

OCR = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
foreach ($t in 'Windows.Media.Ocr.OcrEngine,Windows.Foundation', 'Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics',
               'Windows.Storage.StorageFile,Windows.Storage', 'Windows.Globalization.Language,Windows.Globalization') {
    [void][Type]::GetType("$t,ContentType=WindowsRuntime") }
$asTask = [WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }
function Wait-Op($op, $type) { $t = $asTask[0].MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(); $t.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('en-US'))
if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
[Console]::Out.WriteLine('ready'); [Console]::Out.Flush()
while ($path = [Console]::In.ReadLine()) {
    try {
        $file = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Wait-Op ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
        $decoder = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Wait-Op ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $stream.Dispose()
        $lines = @(foreach ($l in $result.Lines) { $ws = @($l.Words | ForEach-Object { $_ }); $r = $ws[0].BoundingRect; $e = $ws[-1].BoundingRect
            @{ text = $l.Text; x = [int]$r.X; y = [int]$r.Y; r = [int]($e.X + $e.Width); h = [int]$r.Height } })
        [Console]::Out.WriteLine((ConvertTo-Json -Compress -InputObject $lines))
    } catch { [Console]::Out.WriteLine((ConvertTo-Json -Compress -InputObject @{ error = "$_" })) }
    [Console]::Out.Flush()
}
"""

user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
for fn, res, args in (
        (user.GetDC, w.HDC, [w.HWND]), (user.ReleaseDC, ctypes.c_int, [w.HWND, w.HDC]),
        (user.PrintWindow, w.BOOL, [w.HWND, w.HDC, w.UINT]), (user.IsIconic, w.BOOL, [w.HWND]),
        (user.GetClientRect, w.BOOL, [w.HWND, ctypes.c_void_p]),
        (gdi.CreateCompatibleDC, w.HDC, [w.HDC]), (gdi.DeleteDC, w.BOOL, [w.HDC]),
        (gdi.CreateCompatibleBitmap, w.HBITMAP, [w.HDC, ctypes.c_int, ctypes.c_int]),
        (gdi.SelectObject, w.HGDIOBJ, [w.HDC, w.HGDIOBJ]), (gdi.DeleteObject, w.BOOL, [w.HGDIOBJ]),
        (gdi.SetStretchBltMode, ctypes.c_int, [w.HDC, ctypes.c_int]),
        (gdi.StretchBlt, w.BOOL, [w.HDC] + [ctypes.c_int] * 4 + [w.HDC] + [ctypes.c_int] * 4 + [w.DWORD]),
        (gdi.GetDIBits, ctypes.c_int, [w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT])):
    fn.restype, fn.argtypes = res, args


def game_window():
    hits = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(hwnd, _):
        text = ctypes.create_unicode_buffer(200)
        user.GetWindowTextW(hwnd, text, 200)
        if text.value.startswith(TITLE) and user.IsWindowVisible(hwnd):
            hits.append(hwnd)
        return True

    user.EnumWindows(visit, 0)
    return hits[0] if hits else None


def capture(path, area=None, zoom=1):
    """Save the game's window, or an area (x, y, width, height) of it enlarged, as a BMP file.
    Returns the window's (width, height), or None if it is minimised."""
    try:
        user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        pass
    hwnd = game_window()
    if not hwnd or user.IsIconic(hwnd):
        return None
    rect = w.RECT()
    user.GetClientRect(hwnd, ctypes.byref(rect))
    width, height = rect.right, rect.bottom
    if width < 200 or height < 200:
        return None
    screen = user.GetDC(None)
    dc = gdi.CreateCompatibleDC(screen)
    bitmap = gdi.CreateCompatibleBitmap(screen, width, height)
    old = gdi.SelectObject(dc, bitmap)
    try:
        if not user.PrintWindow(hwnd, dc, 3):       # client area, including what the GPU drew
            return None
        size = width, height
        if area:
            x, y, width, height = area
            part = gdi.CreateCompatibleDC(screen)
            bigger = gdi.CreateCompatibleBitmap(screen, width * zoom, height * zoom)
            before = gdi.SelectObject(part, bigger)
            gdi.SetStretchBltMode(part, 4)          # smooth
            gdi.StretchBlt(part, 0, 0, width * zoom, height * zoom, dc, x, y, width, height, 0x00CC0020)
            gdi.SelectObject(part, before)
            gdi.DeleteDC(part)
            gdi.SelectObject(dc, old)
            gdi.DeleteObject(bitmap)
            bitmap, width, height = bigger, width * zoom, height * zoom
        else:
            gdi.SelectObject(dc, old)
        header = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 32, 0, width * height * 4, 0, 0, 0, 0)
        info = ctypes.create_string_buffer(header, 40)
        pixels = ctypes.create_string_buffer(width * height * 4)
        gdi.GetDIBits(dc, bitmap, 0, height, pixels, info, 0)
    finally:
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)
        user.ReleaseDC(None, screen)
    with open(path, "wb") as f:
        f.write(struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54) + header + pixels.raw[:width * height * 4])
    return size


def mark_green(path, size, lines):
    """Note which text stands on green, as a finished mission step does: line["green"]."""
    width, height = size
    with open(path, "rb") as f:
        for line in lines:
            x, y = max(0, line["x"] - max(4, line["h"] // 3)), line["y"] + line["h"] // 2
            if x < width and y < height:
                f.seek(54 + 4 * ((height - 1 - y) * width + x))     # the last row comes first
                b, g, r, _ = f.read(4)
                line["green"] = g > r + 35 and g > b + 20


def radio_area(lines, size):
    """Where the game's radio window is, given the text on the screen: (x, y, width, height), or None."""
    title = next((l for l in lines if re.fullmatch(r"\W*Communications?\W*", l["text"])), None)
    if not title or not any(re.search(r"\d{3}[.,]\d{2,3} ?MHz", l["text"]) and 0 < l["y"] - title["y"] < 0.12 * size[1] for l in lines):
        return None
    k = size[1] / 1080
    x, y = max(0, int(title["x"] - 50 * k)), max(0, int(title["y"] - 10 * k))
    return x, y, min(int(510 * k), size[0] - x), min(int(610 * k), size[1] - y)


def schedule_area(lines, size):
    """Where a Career mission's two airports stand: one of the codes is often not seen at all at normal size."""
    width, height = size
    if any(re.fullmatch(r"\W*Mission Schedule\W*", l["text"]) and l["x"] < 0.1 * width and 0.55 * height < l["y"] < 0.65 * height for l in lines):
        return 0, int(0.593 * height), int(0.302 * width), int(0.111 * height)
    return None


def balance_area(lines, size):
    """Where a balance of a million credits and more stands: Windows' text recognition skips "1,024,806" and reads only "cr."."""
    for l in lines:
        if l["y"] < 0.06 * size[1] and l["x"] > 0.6 * size[0] and re.search(r"\bcr\b\W*$", l["text"], re.I) and not re.search(r"[,.]\s?\d{3}\s*cr\b", l["text"], re.I):
            x, y = max(0, l["x"] - 12), max(0, l["y"] - 14)
            return x, y, min(l["r"] + 12, size[0]) - x, l["h"] + 28
    return None


def wipe_commas(path):
    """Take the commas out of a small picture of light text on dark: without them the number is read."""
    with open(path, "r+b") as f:
        data = bytearray(f.read())
        width, height = struct.unpack_from("<ii", data, 18)
        at = lambda x, y: 54 + 4 * ((height - 1 - y) * width + x)
        light = [[y for y in range(height) if min(data[at(x, y):at(x, y) + 3]) > 150] for x in range(width)]
        rows = [y for column in light for y in column]
        if not rows:
            return
        low = min(rows) + 0.6 * (max(rows) - min(rows))
        start = None
        for x in range(width + 1):
            if x < width and light[x]:
                start = x if start is None else start
            elif start is not None:
                if min(y for column in light[start:x] for y in column) > low:
                    for k in range(max(0, start - 2), min(width, x + 2)):
                        for y in range(int(low), height):
                            data[at(k, y):at(k, y) + 4] = data[at(k, 1):at(k, 1) + 4]
                start = None
        f.seek(0)
        f.write(data)


class Locked(OSError):
    """No file can be written for the picture just now."""


class Reader:
    """A background thread that keeps the latest text on the game's screen, so flying never waits for it."""

    def __init__(self, every=1.0):
        self.every = every
        base = os.path.join(tempfile.gettempdir(), f"msfs-bot-{os.getpid()}")
        # Windows keeps a picture open for a moment after reading it, so take turns.
        self.paths = [f"{base}-{n}.bmp" for n in range(4)]
        self.latest = None          # (serial number, [{"text", "x", "y", "r", "h"}], (width, height))
        self.error = None
        self._turn = 0
        self._stop = threading.Event()
        self._script = base + ".ps1"
        with open(self._script, "w", encoding="utf-8") as f:
            f.write(OCR)
        self._process = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", self._script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            if self._process.stdout.readline().strip() != "ready":
                self.error = "Windows text recognition did not start"
                return
            serial = 0
            while not self._stop.is_set():
                try:
                    serial = self._look(serial)
                except Locked as e:         # it passes: look again, never go blind for the rest of the flight
                    self.error = str(e)
                if self._process.poll() is not None:
                    return
                self._stop.wait(self.every)
        except (OSError, ValueError) as e:
            self.error = str(e)

    def _look(self, serial):
        """Read the screen once. Returns the serial number of the latest text."""
        path, size = self._picture()
        if size is None:
            self.error = "the game window is minimised or missing"
            return serial
        answer = self._recognise(path)
        if isinstance(answer, list):
            mark_green(path, size, answer)
        radio = radio_area(answer, size) if isinstance(answer, list) else None
        area = radio or (schedule_area(answer, size) if isinstance(answer, list) else None)
        if area:        # small print on blue buttons: look at it again, enlarged
            path, near = self._picture(area, 2)
            near = near and self._recognise(path)
            if isinstance(near, list):
                x, y, width, height = area
                answer = [l for l in answer if not (x <= l["x"] < x + width and y <= l["y"] < y + height)]
                answer += [dict(text=l["text"], x=x + l["x"] // 2, y=y + l["y"] // 2, r=x + l["r"] // 2,
                                h=l["h"] // 2, **({"radio": True} if radio else {})) for l in near]
        area = balance_area(answer, size) if isinstance(answer, list) else None
        if area:
            path, near = self._picture(area)
            if near:
                wipe_commas(path)
                near = self._recognise(path)
            if isinstance(near, list):
                x, y, _, _ = area
                answer += [dict(text=l["text"], x=x + l["x"], y=y + l["y"], r=x + l["r"], h=l["h"], balance=True) for l in near]
        if isinstance(answer, dict) and "error" in answer:
            self.error = answer["error"]
            return serial
        self.error = None
        self.latest = (serial + 1, answer, size)
        return serial + 1

    def _picture(self, *how):
        """(file, size) of a new picture, in the first file that Windows does not still hold open."""
        for attempt in range(3 * len(self.paths)):
            self._turn += 1
            path = self.paths[self._turn % len(self.paths)]
            try:
                return path, capture(path, *how)
            except OSError:
                if attempt >= len(self.paths):
                    time.sleep(0.2)
        raise Locked("Windows keeps the pictures of the screen locked")

    def _recognise(self, path):
        self._process.stdin.write(path + "\n")
        self._process.stdin.flush()
        return json.loads(self._process.stdout.readline() or '{"error": "text recognition stopped"}')

    def close(self):
        self._stop.set()
        self._thread.join(3)
        self._process.kill()
        self._process.wait(3)
        for path in (*self.paths, self._script):
            try:
                os.remove(path)
            except OSError:
                pass
