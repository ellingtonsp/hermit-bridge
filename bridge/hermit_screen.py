"""The computer's own screen, for the app's live view of it: pictures of the main display, and the pointer and
keys sent back. macOS only, through the system's own CoreGraphics by ctypes, so nothing is installed for it.

macOS guards both halves: the program running the bridge needs Screen Recording for the pictures and
Accessibility for the pointer and keys, each granted by a person in System Settings. Without the first, the
system hands back the desktop with no windows on it, so a picture is refused instead of shown.
See docs/MAC-SCREEN.md."""

import ctypes
import ctypes.util
import subprocess
import sys
import threading
import time
import zlib
from ctypes import Structure, byref, c_bool, c_char_p, c_double, c_int32, c_int64, c_long, c_size_t, c_uint16, c_uint32, c_uint64, c_void_p


class ScreenError(Exception):
    pass


class CGPoint(Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class CGSize(Structure):
    _fields_ = [("width", c_double), ("height", c_double)]


class CGRect(Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


# The longest side of a picture, in pixels: one for the small picture in a corner, one for the full view.
SIZES = (640, 1920)
IDLE = 12
FRAME_WAIT = 5.0
# Virtual key codes, which are the same on every Mac keyboard layout for these.
KEYS = {"Enter": 36, "Backspace": 51, "Tab": 48, "Escape": 53, "Space": 49, "Left": 123, "Right": 124, "Down": 125,
        "Up": 126, "Home": 115, "End": 119, "PageUp": 116, "PageDown": 121, "Delete": 117,
        "F1": 122, "F2": 120, "F3": 99, "F4": 118, "F5": 96, "F6": 97, "F7": 98, "F8": 100, "F9": 101, "F10": 109,
        "F11": 103, "F12": 111}
# The rest are for shortcuts, where they sit on a US keyboard. Typed text goes as characters instead.
KEYS |= {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
         "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27,
         "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41,
         "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50}
MODIFIERS = {"shift": 1 << 17, "control": 1 << 18, "option": 1 << 19, "command": 1 << 20}
MOVED, LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP, LEFT_DRAGGED, RIGHT_DRAGGED = 5, 1, 2, 3, 4, 6, 7

# A button held from the app is let go after this long without a word: the app says where the pointer is every
# couple of seconds while one is down, so silence means its connection went, and a Mac left mid-drag is stuck.
HELD_FOR = 8.0


class Held:
    """The mouse button a live view has down, let go by itself if nothing more is heard."""

    def __init__(self, let_go, after: float | None = None):
        self.let_go, self.after = let_go, after
        self.lock = threading.Lock()
        self.button, self.at, self.timer = None, (0.0, 0.0), None

    def _wait(self) -> None:
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(HELD_FOR if self.after is None else self.after, self._lost)
        self.timer.daemon = True
        self.timer.start()

    def _lost(self) -> None:
        at = self.at
        if button := self.up():
            try:
                self.let_go(button, at)
            except Exception as error:  # Nobody is waiting on this, and the page or the screen may be gone.
                print(f"live view: button not let go: {type(error).__name__}", flush=True)

    def down(self, button: str, at) -> None:
        with self.lock:
            self.button, self.at = button, at
            self._wait()

    def moved(self, at) -> str | None:
        """The button that's down, if any, now at a new spot."""
        with self.lock:
            if self.button:
                self.at = at
                self._wait()
            return self.button

    def up(self) -> str | None:
        with self.lock:
            button, self.button = self.button, None
            if self.timer:
                self.timer.cancel()
                self.timer = None
            return button


_libraries = None
_load = threading.Lock()


def libraries():
    """CoreGraphics, CoreFoundation, ImageIO and ApplicationServices with their signatures set, or None off a Mac."""
    global _libraries
    with _load:
        if _libraries is None:
            _libraries = _open() if sys.platform == "darwin" else False
        return _libraries or None


def _open():
    try:
        cg, cf, io, ax = (ctypes.CDLL(ctypes.util.find_library(name)) for name in
                          ("CoreGraphics", "CoreFoundation", "ImageIO", "ApplicationServices"))
    except (OSError, TypeError):
        return False
    signatures = {
        cg: {"CGMainDisplayID": (c_uint32, []), "CGDisplayBounds": (CGRect, [c_uint32]),
             "CGDisplayCreateImage": (c_void_p, [c_uint32]), "CGImageGetWidth": (c_size_t, [c_void_p]),
             "CGImageGetHeight": (c_size_t, [c_void_p]), "CGColorSpaceCreateDeviceRGB": (c_void_p, []),
             "CGBitmapContextCreate": (c_void_p, [c_void_p, c_size_t, c_size_t, c_size_t, c_size_t, c_void_p, c_uint32]),
             "CGBitmapContextGetData": (c_void_p, [c_void_p]), "CGBitmapContextGetBytesPerRow": (c_size_t, [c_void_p]),
             "CGContextSetInterpolationQuality": (None, [c_void_p, c_int32]),
             "CGContextDrawImage": (None, [c_void_p, CGRect, c_void_p]),
             "CGBitmapContextCreateImage": (c_void_p, [c_void_p]),
             "CGPreflightScreenCaptureAccess": (c_bool, []), "CGRequestScreenCaptureAccess": (c_bool, []),
             "CGEventCreateMouseEvent": (c_void_p, [c_void_p, c_uint32, CGPoint, c_uint32]),
             "CGEventCreateScrollWheelEvent2": (c_void_p, [c_void_p, c_uint32, c_uint32, c_int32, c_int32, c_int32]),
             "CGEventCreateKeyboardEvent": (c_void_p, [c_void_p, c_uint16, c_bool]),
             "CGEventKeyboardSetUnicodeString": (None, [c_void_p, c_long, c_void_p]),
             "CGEventSetIntegerValueField": (None, [c_void_p, c_uint32, c_int64]),
             "CGEventSetFlags": (None, [c_void_p, c_uint64]), "CGEventPost": (None, [c_uint32, c_void_p])},
        cf: {"CFRelease": (None, [c_void_p]), "CFDataCreateMutable": (c_void_p, [c_void_p, c_long]),
             "CFDataGetLength": (c_long, [c_void_p]), "CFDataGetBytePtr": (c_void_p, [c_void_p]),
             "CFStringCreateWithCString": (c_void_p, [c_void_p, c_char_p, c_uint32]),
             "CFNumberCreate": (c_void_p, [c_void_p, c_long, c_void_p]),
             "CFDictionaryCreate": (c_void_p, [c_void_p, c_void_p, c_void_p, c_long, c_void_p, c_void_p])},
        io: {"CGImageDestinationCreateWithData": (c_void_p, [c_void_p, c_void_p, c_size_t, c_void_p]),
             "CGImageDestinationAddImage": (None, [c_void_p, c_void_p, c_void_p]),
             "CGImageDestinationFinalize": (c_bool, [c_void_p])},
        ax: {"AXIsProcessTrusted": (c_bool, []), "AXIsProcessTrustedWithOptions": (c_bool, [c_void_p])},
    }
    try:
        for library, functions in signatures.items():
            for name, (result, arguments) in functions.items():
                function = getattr(library, name)
                function.restype, function.argtypes = result, arguments
    except AttributeError:
        return False
    return cg, cf, io, ax


FRESH_CHECK = ("import ctypes, ctypes.util; cg = ctypes.CDLL(ctypes.util.find_library('CoreGraphics')); "
               "cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool; print(int(cg.CGPreflightScreenCaptureAccess()))")
FRESH_FOR = 3.0
fresh_seen = (0.0, False)


def fresh_capture() -> bool:
    """Whether a program started now would have Screen Recording. macOS tells a running program only what was
    true when it started, so a yes given since then shows in a new one and not in this one."""
    global fresh_seen
    at, answer = fresh_seen
    if time.monotonic() - at < FRESH_FOR:
        return answer
    try:
        done = subprocess.run([sys.executable, "-I", "-c", FRESH_CHECK], capture_output=True, text=True, timeout=5)
        answer = done.stdout.strip() == "1"
    except (OSError, subprocess.SubprocessError):
        answer = False
    fresh_seen = (time.monotonic(), answer)
    return answer


def status() -> dict:
    """What this computer can do for the view: `supported` is a Mac, `capture` and `control` are macOS's two
    permissions for the program running the bridge. `restart` says Screen Recording was allowed after this
    program started, so it shows only once the bridge has started again."""
    found = libraries()
    if not found:
        return {"supported": False, "capture": False, "control": False, "restart": False}
    cg, _, _, ax = found
    capture = bool(cg.CGPreflightScreenCaptureAccess())
    return {"supported": True, "capture": capture, "control": bool(ax.AXIsProcessTrusted()),
            "restart": not capture and fresh_capture()}


def ask() -> dict:
    """Has macOS ask for whichever permission is missing, on the computer's own screen. Only a person there can
    say yes. macOS asks once: after that it's a switch in System Settings, Privacy & Security."""
    found = libraries()
    if not found:
        return status()
    cg, cf, _, ax = found
    if not cg.CGPreflightScreenCaptureAccess():
        cg.CGRequestScreenCaptureAccess()
    if not ax.AXIsProcessTrusted():
        key = c_void_p.in_dll(ax, "kAXTrustedCheckOptionPrompt")
        yes = c_void_p.in_dll(cf, "kCFBooleanTrue")
        options = cf.CFDictionaryCreate(None, (c_void_p * 1)(key), (c_void_p * 1)(yes), 1,
                                        ctypes.addressof(c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                                        ctypes.addressof(c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
        ax.AXIsProcessTrustedWithOptions(options)
        cf.CFRelease(options)
    return status()


def scaled(width: int, height: int, limit: int) -> tuple[int, int]:
    """A picture's size with its longest side at most `limit`, never made larger than the screen."""
    factor = min(1.0, limit / max(width, height, 1))
    return max(1, round(width * factor)), max(1, round(height * factor))


def grab(limit: int, last: int | None = None, quality: float = 0.6) -> tuple[bytes | None, int, tuple[int, int]]:
    """The main display as a JPEG no longer than `limit` on a side, with a mark of what's on it and its size.
    No JPEG when the mark is `last`: nothing moved, so there's nothing to send."""
    found = libraries()
    if not found:
        raise ScreenError("This computer's screen can't be shown")
    cg, cf, io, _ = found
    if not cg.CGPreflightScreenCaptureAccess():
        raise ScreenError("The computer hasn't allowed screen recording yet")
    image = cg.CGDisplayCreateImage(cg.CGMainDisplayID())
    if not image:
        raise ScreenError("The computer's screen is off")
    held = [image]
    try:
        width, height = scaled(cg.CGImageGetWidth(image), cg.CGImageGetHeight(image), limit)
        space = cg.CGColorSpaceCreateDeviceRGB()
        held.append(space)
        context = cg.CGBitmapContextCreate(None, width, height, 8, 0, space, 6)  # RGB, the fourth byte unused
        if not context:
            raise ScreenError("The computer's screen couldn't be read")
        held.append(context)
        cg.CGContextSetInterpolationQuality(context, 2)
        cg.CGContextDrawImage(context, CGRect(CGPoint(0, 0), CGSize(width, height)), image)
        pixels = ctypes.string_at(cg.CGBitmapContextGetData(context), cg.CGBitmapContextGetBytesPerRow(context) * height)
        mark = zlib.crc32(pixels)
        if mark == last:
            return None, mark, (width, height)
        small = cg.CGBitmapContextCreateImage(context)
        held.append(small)
        data = cf.CFDataCreateMutable(None, 0)
        held.append(data)
        kind = cf.CFStringCreateWithCString(None, b"public.jpeg", 0x08000100)
        held.append(kind)
        destination = io.CGImageDestinationCreateWithData(data, kind, 1, None)
        held.append(destination)
        amount = c_double(quality)
        number = cf.CFNumberCreate(None, 13, byref(amount))
        held.append(number)
        options = cf.CFDictionaryCreate(None, (c_void_p * 1)(c_void_p.in_dll(io, "kCGImageDestinationLossyCompressionQuality")),
                                        (c_void_p * 1)(number), 1,
                                        ctypes.addressof(c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                                        ctypes.addressof(c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
        held.append(options)
        io.CGImageDestinationAddImage(destination, small, options)
        if not io.CGImageDestinationFinalize(destination):
            raise ScreenError("The computer's screen couldn't be read")
        return ctypes.string_at(cf.CFDataGetBytePtr(data), cf.CFDataGetLength(data)), mark, (width, height)
    finally:
        for item in reversed(held):
            if item:
                cf.CFRelease(item)


class ScreenView:
    """Pictures of the screen while someone is watching, and none once they've gone: a thread that looks about
    six times a second and keeps a picture only when the screen has changed."""

    def __init__(self, limit: int, grab=grab, pause: float = 0.16):
        self.limit, self.grab, self.pause = limit, grab, pause
        self.seq, self.frame, self.size = 0, b"", (0, 0)
        self.error: str | None = None
        self.closed = False
        self.seen = time.monotonic()
        self.changed = threading.Condition()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        mark = None
        while not self.closed and time.monotonic() - self.seen < IDLE:
            started = time.monotonic()
            try:
                frame, mark, size = self.grab(self.limit, mark)
                error = None
            except ScreenError as problem:
                frame, error, size = None, str(problem), self.size
            with self.changed:
                if frame:
                    self.seq, self.frame, self.size = self.seq + 1, frame, size
                if frame or error != self.error:
                    self.error = error
                    self.changed.notify_all()
            # A refusal isn't asked again many times a second.
            time.sleep(2 if error else max(0.02, self.pause - (time.monotonic() - started)))
        with self.changed:
            self.closed = True
            self.changed.notify_all()

    def next_frame(self, after: int) -> tuple[int, bytes, tuple]:
        self.seen = time.monotonic()
        with self.changed:
            self.changed.wait_for(lambda: self.seq > after or self.closed or self.error, timeout=FRAME_WAIT)
            if self.error:
                raise ScreenError(self.error)
            return self.seq, self.frame, self.size


views: dict[int, ScreenView] = {}
views_lock = threading.Lock()


def view(limit: int) -> ScreenView:
    """The pictures at the size nearest what was asked for, started on first use."""
    size = min(SIZES, key=lambda known: abs(known - limit))
    with views_lock:
        found = views.get(size)
        if found is None or found.closed:
            wake()
            found = views[size] = ScreenView(size)
        return found


def boot() -> str | None:
    """What macOS calls this start of the computer: different on every Mac, and after every restart."""
    try:
        done = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True, timeout=3)
        return done.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def wake() -> None:
    """Lights a sleeping display, as touching the mouse would, so the first picture isn't of a dark screen."""
    try:
        subprocess.Popen(["/usr/bin/caffeinate", "-u", "-t", "2"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def place(x: float, y: float, bounds: tuple[float, float, float, float]) -> tuple[float, float]:
    """A spot on the picture, as fractions of it, in the display's own points."""
    left, top, width, height = bounds
    return (left + min(1.0, max(0.0, x)) * max(width - 1, 0), top + min(1.0, max(0.0, y)) * max(height - 1, 0))


def pasteboard_count() -> int | None:
    """How many times the clipboard has changed, which tells a copy that worked from one that didn't. None when
    it can't be read."""
    try:
        ctypes.CDLL(ctypes.util.find_library("AppKit"))
        objc = ctypes.CDLL(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype, objc.objc_getClass.argtypes = c_void_p, [c_char_p]
        objc.sel_registerName.restype, objc.sel_registerName.argtypes = c_void_p, [c_char_p]
        send = lambda result: ctypes.CFUNCTYPE(result, c_void_p, c_void_p)(("objc_msgSend", objc))
        board = send(c_void_p)(objc.objc_getClass(b"NSPasteboard"), objc.sel_registerName(b"generalPasteboard"))
        return int(send(c_long)(board, objc.sel_registerName(b"changeCount"))) if board else None
    except (OSError, TypeError, AttributeError):
        return None


def pasteboard(text: str | None = None) -> str:
    """The clipboard's words, or puts `text` there."""
    environment = {"LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"}
    try:
        if text is not None:
            subprocess.run(["/usr/bin/pbcopy"], input=text.encode(), env=environment, timeout=5, check=True)
            return text
        done = subprocess.run(["/usr/bin/pbpaste", "-Prefer", "txt"], capture_output=True, env=environment, timeout=5, check=True)
        return done.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as error:
        raise ScreenError("The computer's clipboard couldn't be used") from error


def copied(press, wait: float = 1.0) -> str:
    """What a copy put on the clipboard, once it's there. Never what was on it before: that isn't what was asked
    for, and may be a password."""
    before = pasteboard_count()
    press()
    deadline = time.monotonic() + wait
    while before is not None and time.monotonic() < deadline:
        if pasteboard_count() != before:
            return pasteboard()[:200_000]
        time.sleep(0.03)
    return ""


def _let_go(button: str, at) -> None:
    act({"kind": "up", "x": at[0], "y": at[1], "button": button})


held = Held(_let_go)


def act(fields: dict) -> dict | None:
    """The pointer and the keys: a click, a right-click, a drag, a button pressed, moved and let go, scrolling,
    typing, a named key, and copy and paste. Placed by fractions of the picture. Only what's listed here: no
    other event can be asked for."""
    found = libraries()
    if not found:
        raise ScreenError("This computer's screen can't be used from here")
    cg, cf, _, ax = found
    if not ax.AXIsProcessTrusted():
        raise ScreenError("The computer hasn't allowed control yet")
    box = cg.CGDisplayBounds(cg.CGMainDisplayID())
    bounds = (box.origin.x, box.origin.y, box.size.width, box.size.height)
    spot = lambda x, y: CGPoint(*place(float(x or 0), float(y or 0), bounds))

    def post(event) -> None:
        if event:
            cg.CGEventPost(0, event)
            cf.CFRelease(event)

    flags = 0
    for name in fields.get("modifiers") or []:
        flags |= MODIFIERS.get(str(name), 0)

    def mouse(kind: int, at: CGPoint, button: int = 0, clicks: int = 0) -> None:
        event = cg.CGEventCreateMouseEvent(None, kind, at, button)
        if event and clicks:
            cg.CGEventSetIntegerValueField(event, 1, clicks)
        if event and flags:
            cg.CGEventSetFlags(event, flags)
        post(event)

    def press(key: str, flags: int) -> None:
        for down in (True, False):
            event = cg.CGEventCreateKeyboardEvent(None, KEYS[key], down)
            if event:
                cg.CGEventSetFlags(event, flags)
            post(event)

    kind = fields.get("kind")
    at = spot(fields.get("x"), fields.get("y"))
    where = (float(fields.get("x") or 0), float(fields.get("y") or 0))
    clicks = fields.get("clicks") if fields.get("clicks") in (1, 2, 3) else 1
    if kind == "move":
        button = held.moved(where)
        mouse({"left": LEFT_DRAGGED, "right": RIGHT_DRAGGED}.get(button, MOVED), at, button=int(button == "right"))
    elif kind == "down":
        right = fields.get("button") == "right"
        # Whatever was still down is let go first, so two views can't leave a button stuck.
        if button := held.up():
            mouse(RIGHT_UP if button == "right" else LEFT_UP, at, button=int(button == "right"), clicks=1)
        mouse(MOVED, at)
        mouse(RIGHT_DOWN if right else LEFT_DOWN, at, button=int(right), clicks=clicks)
        held.down("right" if right else "left", where)
    elif kind == "up":
        right = (held.up() or fields.get("button")) == "right"
        mouse(RIGHT_UP if right else LEFT_UP, at, button=int(right), clicks=clicks)
    elif kind in ("copy", "cut"):
        return {"text": copied(lambda: press("c" if kind == "copy" else "x", MODIFIERS["command"]))}
    elif kind == "paste":
        pasteboard(str(fields.get("text") or "")[:200_000])
        press("v", MODIFIERS["command"])
    elif kind == "tap":
        clicks = 2 if fields.get("clicks") == 2 else 1
        mouse(MOVED, at)
        mouse(LEFT_DOWN, at, clicks=clicks)
        mouse(LEFT_UP, at, clicks=clicks)
    elif kind == "rightclick":
        mouse(MOVED, at)
        mouse(RIGHT_DOWN, at, button=1, clicks=1)
        mouse(RIGHT_UP, at, button=1, clicks=1)
    elif kind == "drag":
        points = [spot(p[0], p[1]) for p in (fields.get("points") or [])[:200] if isinstance(p, (list, tuple)) and len(p) == 2]
        if len(points) < 2:
            return
        mouse(MOVED, points[0])
        mouse(LEFT_DOWN, points[0], clicks=1)
        for point in points[1:]:
            # Apps take a drag from movement over time. All at once, a window or a slider stays where it was.
            time.sleep(0.008)
            mouse(LEFT_DRAGGED, point)
        mouse(LEFT_UP, points[-1], clicks=1)
    elif kind == "scroll":
        mouse(MOVED, at)
        # The wheel's way round: a positive turn moves the content down, so a finger's travel is turned over.
        post(cg.CGEventCreateScrollWheelEvent2(None, 0, 2, -int(max(-2000, min(2000, float(fields.get("dy") or 0)))),
                                               -int(max(-2000, min(2000, float(fields.get("dx") or 0)))), 0))
    elif kind == "text":
        for character in str(fields.get("text") or "")[:2000]:
            units = character.encode("utf-16-le")
            for down in (True, False):
                event = cg.CGEventCreateKeyboardEvent(None, 0, down)
                if event:
                    cg.CGEventKeyboardSetUnicodeString(event, len(units) // 2, units)
                post(event)
            time.sleep(0.004)
    elif kind == "key" and (key := str(fields.get("key") or "")) in KEYS:
        press(key, flags)
    else:
        raise ScreenError("Unknown input")
