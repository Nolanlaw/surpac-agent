"""PrintWindow pixels for an already ownership-checked private Surpac window.

Called only in the existing one-use controls helper, never the host UI thread.
No desktop bitmap, input, activation, BitBlt fallback or security changes.
"""
import ctypes as C
from ctypes import wintypes as W
import io


class BitmapHeader(C.Structure):
    _fields_ = [("size", W.DWORD), ("width", W.LONG), ("height", W.LONG),
                ("planes", W.WORD), ("bitcount", W.WORD), ("compression", W.DWORD),
                ("image_size", W.DWORD), ("xppm", W.LONG), ("yppm", W.LONG),
                ("used", W.DWORD), ("important", W.DWORD)]


def capture_window_png(client, window_id):
    """Caller first selects this HWND from the current owned private desktop."""
    from PIL import Image
    u = client.u
    rect = W.RECT()
    if not u.GetWindowRect(window_id, C.byref(rect)):
        raise C.WinError(C.get_last_error())
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if not 1 <= width <= 4096 or not 1 <= height <= 4096 or width * height > 16_000_000:
        raise ValueError("Owned window exceeds supported capture dimensions")
    g = C.WinDLL("gdi32", use_last_error=True)
    u.GetWindowDC.argtypes, u.GetWindowDC.restype = [W.HWND], W.HDC
    u.ReleaseDC.argtypes = [W.HWND, W.HDC]
    u.PrintWindow.argtypes, u.PrintWindow.restype = [W.HWND, W.HDC, W.UINT], W.BOOL
    g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [W.HDC], W.HDC
    g.CreateCompatibleBitmap.argtypes, g.CreateCompatibleBitmap.restype = [W.HDC, C.c_int, C.c_int], W.HBITMAP
    g.SelectObject.argtypes, g.SelectObject.restype = [W.HDC, W.HGDIOBJ], W.HGDIOBJ
    g.DeleteObject.argtypes, g.DeleteDC.argtypes = [W.HGDIOBJ], [W.HDC]
    g.GetDIBits.argtypes, g.GetDIBits.restype = [W.HDC, W.HBITMAP, W.UINT, W.UINT, C.c_void_p, C.POINTER(BitmapHeader), W.UINT], C.c_int
    dc = mem = bitmap = previous = 0
    try:
        dc = u.GetWindowDC(window_id)
        if not dc:
            raise RuntimeError("GetWindowDC failed for the owned window")
        mem = g.CreateCompatibleDC(dc)
        if not mem:
            raise RuntimeError("CreateCompatibleDC failed")
        bitmap = g.CreateCompatibleBitmap(dc, width, height)
        if not bitmap:
            raise RuntimeError("CreateCompatibleBitmap failed")
        previous = g.SelectObject(mem, bitmap)
        if not previous or previous == C.c_void_p(-1).value:
            previous = 0
            raise RuntimeError("SelectObject failed")
        if not u.PrintWindow(window_id, mem, 0):
            raise RuntimeError("PrintWindow failed; no desktop capture fallback")
        # GetDIBits requires that the bitmap is not selected in a DC.
        g.SelectObject(mem, previous)
        previous = 0
        header = BitmapHeader(C.sizeof(BitmapHeader), width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0)
        pixels = C.create_string_buffer(width * height * 4)
        if g.GetDIBits(dc, bitmap, 0, height, pixels, C.byref(header), 0) != height:
            raise RuntimeError("GetDIBits did not return the full owned window")
        image = Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX")
        output = io.BytesIO()
        image.save(output, format="PNG")
        data = output.getvalue()
        if len(data) > 3 * 1024 * 1024:
            raise ValueError("Owned window PNG exceeds 3 MiB")
        return data
    finally:
        if previous:
            g.SelectObject(mem, previous)
        if bitmap:
            g.DeleteObject(bitmap)
        if mem:
            g.DeleteDC(mem)
        if dc:
            u.ReleaseDC(window_id, dc)
