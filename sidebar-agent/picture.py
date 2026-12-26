"""Makes small PNG pictures of the screen or of a photo, with Windows' own GDI+."""

import ctypes
import tempfile
from ctypes import wintypes
from pathlib import Path


LONGEST = 1600  # enough to read text, and still quick for the model
PNG = (0x557CF406, 0x1A04, 0x11D3, bytes([0x9A, 0x73, 0, 0, 0xF8, 0x1E, 0xF3, 0x2E]))


class PictureError(Exception):
    pass


class _Guid(ctypes.Structure):
    _fields_ = [
        ("a", ctypes.c_uint32),
        ("b", ctypes.c_uint16),
        ("c", ctypes.c_uint16),
        ("d", ctypes.c_ubyte * 8),
    ]


class _Startup(ctypes.Structure):
    _fields_ = [
        ("version", ctypes.c_uint32),
        ("callback", ctypes.c_void_p),
        ("no_thread", ctypes.c_int),
        ("no_codecs", ctypes.c_int),
    ]


class _Gdiplus:
    def __enter__(self):
        self.library, self.token = ctypes.WinDLL("gdiplus"), ctypes.c_size_t()
        self("GdiplusStartup", ctypes.byref(self.token), ctypes.byref(_Startup(1)), None)
        return self

    def __exit__(self, *_):
        self.library.GdiplusShutdown(self.token)

    def __call__(self, name: str, *arguments) -> None:
        code = getattr(self.library, name)(*arguments)
        if code:
            raise PictureError(f"This picture could not be read ({name}: {code}).")

    def small_png(self, image: ctypes.c_void_p) -> bytes:
        width, height = ctypes.c_uint(), ctypes.c_uint()
        self("GdipGetImageWidth", image, ctypes.byref(width))
        self("GdipGetImageHeight", image, ctypes.byref(height))
        scale = min(1, LONGEST / max(width.value, height.value))
        w, h = max(1, int(width.value * scale)), max(1, int(height.value * scale))
        small, graphics = ctypes.c_void_p(), ctypes.c_void_p()
        self("GdipCreateBitmapFromScan0", w, h, 0, 0x21808, None, ctypes.byref(small))
        try:
            self("GdipGetImageGraphicsContext", small, ctypes.byref(graphics))
            self("GdipGraphicsClear", graphics, ctypes.c_uint32(0xFFFFFFFF))
            self("GdipSetInterpolationMode", graphics, 7)
            self("GdipDrawImageRectI", graphics, image, 0, 0, w, h)
            self("GdipDeleteGraphics", graphics)
            with tempfile.TemporaryDirectory() as folder:
                file = Path(folder) / "picture.png"
                kind = _Guid(*PNG[:3], (ctypes.c_ubyte * 8)(*PNG[3]))
                name = ctypes.c_wchar_p(str(file))
                self("GdipSaveImageToFile", small, name, ctypes.byref(kind), None)
                return file.read_bytes()
        finally:
            self.library.GdipDisposeImage(small)


def photo(path: Path) -> bytes:
    if path.suffix.lower() == ".webp":  # GDI+ does not know it, Ollama does
        return path.read_bytes()
    with _Gdiplus() as gdi:
        image = ctypes.c_void_p()
        gdi("GdipLoadImageFromFile", ctypes.c_wchar_p(str(path)), ctypes.byref(image))
        try:
            return gdi.small_png(image)
        finally:
            gdi.library.GdipDisposeImage(image)


def screenshot() -> bytes:
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for function in (user32.GetDC, gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap):
        function.restype = wintypes.HANDLE
    width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    source = wintypes.HANDLE(user32.GetDC(None))
    memory = wintypes.HANDLE(gdi32.CreateCompatibleDC(source))
    bitmap = wintypes.HANDLE(gdi32.CreateCompatibleBitmap(source, width, height))
    try:
        gdi32.SelectObject.restype = wintypes.HANDLE
        before = wintypes.HANDLE(gdi32.SelectObject(memory, bitmap))
        copied = gdi32.BitBlt(memory, 0, 0, width, height, source, 0, 0, 0x00CC0020)
        gdi32.SelectObject(memory, before)
        if not copied:
            raise PictureError("Windows did not allow a picture of the screen.")
        with _Gdiplus() as gdi:
            image = ctypes.c_void_p()
            gdi("GdipCreateBitmapFromHBITMAP", bitmap, None, ctypes.byref(image))
            try:
                return gdi.small_png(image)
            finally:
                gdi.library.GdipDisposeImage(image)
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, source)
