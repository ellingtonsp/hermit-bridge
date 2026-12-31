"""An Android phone on this computer, for bots and the app: Google's own emulator, run with no window.

The bridge sets it up, starts it, shows it in the app and takes the owner's touches. The plugin's `hermit_phone`
tool loads this same file for a bot's steps. Everything goes through Google's tools: `emulator` runs the phone,
`adb` touches it, and `android` reads what's on its screen as labelled buttons and text. Files and programs
only, no imports from the bridge. See docs/ANDROID-PHONE.md."""

import base64
import contextlib
import fcntl
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zlib
from pathlib import Path
from xml.etree import ElementTree


class PhoneError(Exception):
    """Said to people and bots as it is."""


ROOT = Path.home() / ".hermes" / "hermit" / "android"
SETTINGS = Path.home() / ".hermes" / "app-bridge" / "android.json"
AVD_HOME = Path(os.getenv("ANDROID_AVD_HOME") or Path.home() / ".android" / "avd")
NAME = "hermit-android"
IMAGE = "system-images/android-36/google_apis_playstore/arm64-v8a"
REPOSITORY = "https://dl.google.com/android/repository/"
TERMS = "https://developer.android.com/studio/terms"
# What a full set of Google's tools and one phone take, with room for apps.
ROOM = 15_000_000_000
IDLE = 15 * 60
BOOT = 150
WIDTH, HEIGHT = 1080, 2400
KEYS = {"back": 4, "home": 3, "recents": 187, "enter": 66, "delete": 67, "tab": 61, "escape": 111,
        "up": 19, "down": 20, "left": 21, "right": 22, "home_key": 122, "end_key": 123,
        "page_up": 92, "page_down": 93, "forward_delete": 112, "volume_up": 24, "volume_down": 25, "wake": 224}
PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")


# ---- What's here

def supported() -> str | None:
    """Why this computer can't have the phone, or None when it can."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return "The Android phone needs a Mac with Apple silicon for now."
    return None


def _complete(sdk: Path) -> bool:
    return all((sdk / part).exists() for part in
               ("cmdline-tools/latest/bin/android", "platform-tools/adb", "emulator/emulator", IMAGE + "/system.img"))


def sdk() -> Path | None:
    """Google's tools: the owner's own when they're all there, else the set Hermit downloaded."""
    places = [os.getenv("ANDROID_HOME"), ROOT / "sdk", Path.home() / "Library" / "Android" / "sdk",
              "/opt/homebrew/share/android-commandlinetools"]
    return next((Path(place) for place in places if place and _complete(Path(place))), None)


def made() -> bool:
    return (AVD_HOME / f"{NAME}.avd" / "config.ini").exists()


def settings() -> dict:
    try:
        value = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def choose_bots(bots: list) -> list[str]:
    chosen = sorted({bot for bot in bots if isinstance(bot, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", bot)})
    SETTINGS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = SETTINGS.with_suffix(".new")
    fresh.write_text(json.dumps({**settings(), "bots": chosen}))
    fresh.replace(SETTINGS)
    return chosen


def allowed(profile: str) -> bool:
    return profile in (settings().get("bots") or [])


# ---- Google's programs

def _tool(name: str) -> str:
    found = sdk()
    if not found:
        raise PhoneError("The Android phone isn't set up yet. It's set up in Hermit's Settings, under Integrations.")
    return str(found / {"adb": "platform-tools/adb", "emulator": "emulator/emulator",
                        "android": "cmdline-tools/latest/bin/android"}[name])


def _run(command: list, timeout: float = 20, data: bytes | None = None) -> bytes:
    try:
        done = subprocess.run(command, input=data, stdin=subprocess.DEVNULL if data is None else None,
                              capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PhoneError("The Android phone didn't answer in time") from None
    except OSError:
        raise PhoneError("Google's Android tools couldn't be run") from None
    if done.returncode:
        raise PhoneError("The Android phone didn't take that")
    return done.stdout


_serial: tuple[float, str | None] = (0.0, None)


def serial(fresh: bool = False) -> str | None:
    """The running phone's name to `adb`, found by its own name, since other emulators may be running."""
    global _serial
    at, held = _serial
    if held and not fresh and time.monotonic() - at < 10:
        return held
    if not sdk():
        return None
    found = None
    with contextlib.suppress(PhoneError):
        for line in _run([_tool("adb"), "devices"], 10).decode(errors="replace").splitlines():
            name, _, state = line.partition("\t")
            if name.startswith("emulator-") and state.strip() == "device":
                with contextlib.suppress(PhoneError):
                    if _run([_tool("adb"), "-s", name, "emu", "avd", "name"], 5).decode(errors="replace").splitlines()[:1] == [NAME]:
                        found = name
                        break
    _serial = (time.monotonic(), found)
    return found


def _adb(*words: str, timeout: float = 20, data: bytes | None = None) -> bytes:
    global _serial
    name = serial()
    if not name:
        raise PhoneError("The Android phone is off")
    try:
        return _run([_tool("adb"), "-s", name, *words], timeout, data)
    except PhoneError:
        _serial = (0.0, None)
        raise


def booted() -> bool:
    with contextlib.suppress(PhoneError):
        return bool(serial()) and _adb("shell", "getprop", "sys.boot_completed", timeout=5).strip() == b"1"
    return False


# ---- On and off

def used() -> None:
    """Marks the phone as in use, which keeps it on. Kept as a file's date, since the bridge and each bot's
    gateway are different programs."""
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    (ROOT / "used").touch()


def idle_for() -> float:
    try:
        return max(0.0, time.time() - (ROOT / "used").stat().st_mtime)
    except OSError:
        return 0.0


def _ours() -> int | None:
    """The phone's process, when Hermit started it and it's still that."""
    try:
        pid = int((ROOT / "pid").read_text())
        command = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return pid if NAME in command and "emulator" in command else None


def start(wait: bool = True) -> None:
    """Turns the phone on, with no window, and waits until it answers. One at a time across programs: a second
    caller waits for the first one's phone."""
    if reason := supported():
        raise PhoneError(reason)
    if not (sdk() and made()):
        raise PhoneError("The Android phone isn't set up yet. It's set up in Hermit's Settings, under Integrations.")
    used()
    if booted():
        return
    with open(ROOT / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if serial(fresh=True) is None and _ours() is None:
            with open(ROOT / "phone.log", "wb") as log:
                # A session of its own, so the phone outlives the bridge or gateway that started it.
                started = subprocess.Popen(
                    [_tool("emulator"), "-avd", NAME, "-no-window", "-no-audio", "-no-boot-anim", "-no-metrics"],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                    env={**os.environ, "ANDROID_HOME": str(sdk()), "ANDROID_AVD_HOME": str(AVD_HOME)})
            (ROOT / "pid").write_text(str(started.pid))
            threading.Thread(target=started.wait, daemon=True).start()
        if not wait:
            return
        deadline = time.monotonic() + BOOT
        while time.monotonic() < deadline:
            if serial(fresh=True) and booted():
                used()
                return
            if _ours() is None and serial() is None:
                raise PhoneError("The Android phone stopped while starting. Its log is " + str(ROOT / "phone.log"))
            time.sleep(1)
    raise PhoneError("The Android phone is taking too long to start. Try again in a minute.")


def stop() -> None:
    """Turns the phone off, keeping where it was. Google's emulator saves the phone's state as it closes."""
    global _serial
    if name := serial(fresh=True):
        with contextlib.suppress(PhoneError):
            _run([_tool("adb"), "-s", name, "emu", "kill"], 30)
    _serial = (0.0, None)


def rest(on: bool) -> bool:
    """Turns off a phone Hermit started that nobody has used for a while, or once the switch is off. One the
    owner opened themselves is left alone."""
    if _ours() is None or (on and idle_for() < IDLE):
        return False
    stop()
    return True


# ---- Setting up

job: dict = {}
_job_lock = threading.Lock()


def state() -> dict:
    """Where setup stands and whether the phone is on, for Settings."""
    reason, tools, phone = supported(), sdk() is not None, made()
    on = bool(tools and serial())
    try:
        room = shutil.disk_usage(Path.home()).free
    except OSError:
        room = 0
    return {"supported": reason is None, "reason": reason, "tools": tools, "made": phone, "running": on and booted(),
            "starting": not (on and booted()) and _ours() is not None, "bots": settings().get("bots") or [],
            "room": room, "needs": 0 if tools else ROOM, "terms": TERMS, "job": dict(job) or None}


def set_up(agreed: bool) -> dict:
    """Downloads Google's tools and an Android phone, then turns it on. Only once the owner has agreed to
    Google's terms, which its installer asks for."""
    if reason := supported():
        raise PhoneError(reason)
    if sdk() is None:
        if agreed is not True:
            raise PhoneError("Google's terms need your agreement first.")
        if shutil.disk_usage(Path.home()).free < ROOM:
            raise PhoneError(f"This needs about {ROOM // 1_000_000_000} GB free on the computer.")
    with _job_lock:
        if job.get("step") and not job.get("error"):
            return dict(job)
        job.clear()
        job.update(step="Getting ready", fraction=0.0)
    threading.Thread(target=_set_up, daemon=True).start()
    return dict(job)


def _set_up() -> None:
    try:
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sdk() is None:
            target = ROOT / "sdk"
            if not (target / "cmdline-tools/latest/bin/android").exists():
                _get_tools(target)
            _get_phone(target)
            if sdk() is None:
                raise PhoneError("Google's installer finished, but part of it is missing. Try again.")
        if not made():
            make()
        job.update(step="Starting the phone", fraction=None)
        start()
        job.clear()
    except (PhoneError, OSError, ValueError, ElementTree.ParseError) as error:
        job.update(error=str(error) if isinstance(error, PhoneError) else
                   "The download from Google didn't finish. Check the connection and try again.")
        print(f"android: setup stopped: {type(error).__name__}", flush=True)


def newest_tools(catalog: bytes) -> tuple[str, int, str]:
    """Google's command-line tools for this Mac, from its own list: the file, its size and its checksum."""
    for package in ElementTree.fromstring(catalog).iter("remotePackage"):
        if package.get("path") != "cmdline-tools;latest":
            continue
        for archive in package.iter("archive"):
            if archive.findtext("host-os") == "macosx" and archive.findtext("host-arch") in (None, "aarch64"):
                name, size, mark = (archive.findtext("complete/" + part) or "" for part in ("url", "size", "checksum"))
                if re.fullmatch(r"[\w.-]+\.zip", name) and re.fullmatch(r"[0-9a-f]{40}", mark):
                    return name, int(size), mark
    raise PhoneError("Google's list of Android tools has changed, so Hermit needs an update for this.")


def _get_tools(target: Path) -> None:
    job.update(step="Downloading Google's Android tools", fraction=0.0)
    with urllib.request.urlopen(REPOSITORY + "repository2-3.xml", timeout=30) as answer:
        name, size, mark = newest_tools(answer.read(20_000_000))
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        file, seen, got = Path(folder) / "tools.zip", hashlib.sha1(), 0
        with urllib.request.urlopen(REPOSITORY + name, timeout=30) as answer, open(file, "wb") as out:
            while chunk := answer.read(1 << 20):
                out.write(chunk)
                seen.update(chunk)
                got += len(chunk)
                job["fraction"] = round(min(1.0, got / max(size, 1)), 3)
        if seen.hexdigest() != mark:
            raise PhoneError("The download didn't match Google's checksum, so it wasn't used. Try again.")
        # `ditto` keeps the programs runnable, which Python's own unzip doesn't.
        _run(["/usr/bin/ditto", "-x", "-k", str(file), folder], 120)
        place = target / "cmdline-tools" / "latest"
        place.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(place, ignore_errors=True)
        shutil.move(str(Path(folder) / "cmdline-tools"), place)


def _get_phone(target: Path) -> None:
    job.update(step="Downloading an Android phone, about 2 GB", fraction=None)
    with open(ROOT / "setup.log", "wb") as log:
        going = subprocess.Popen([str(target / "cmdline-tools/latest/bin/android"), f"--sdk={target}", "sdk", "install",
                                  "platform-tools", "emulator", IMAGE],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        with contextlib.suppress(OSError):
            going.stdin.write(b"y\n" * 20)  # the terms, which the owner agreed to in the app
            going.stdin.close()
        while piece := going.stdout.read1(4096):
            log.write(piece)
            # It says a part is done, never how far one is, so the app shows work going on and no amount.
            if re.search(rb"arm64-v8a-[^\r\n]*\.zip[^\r\n]*100%", piece):
                job.update(step="Unpacking the phone")
        if going.wait():
            raise PhoneError("Google's installer stopped. Try again, or look at " + str(ROOT / "setup.log"))


def make() -> None:
    """The phone itself: a Pixel's screen, the Play Store, and room for apps."""
    folder = AVD_HOME / f"{NAME}.avd"
    folder.mkdir(parents=True, exist_ok=True)
    (AVD_HOME / f"{NAME}.ini").write_text(f"avd.ini.encoding=UTF-8\npath={folder}\npath.rel=avd/{NAME}.avd\ntarget=android-36\n")
    lines = {"AvdId": NAME, "avd.ini.displayname": "Hermit", "avd.ini.encoding": "UTF-8", "PlayStore.enabled": "yes",
             "abi.type": "arm64-v8a", "hw.cpu.arch": "arm64", "hw.cpu.ncore": 4, "hw.ramSize": "4G",
             "disk.dataPartition.size": "10G", "hw.gpu.enabled": "yes", "hw.gpu.mode": "auto", "hw.keyboard": "yes",
             "hw.lcd.width": WIDTH, "hw.lcd.height": HEIGHT, "hw.lcd.density": 420, "hw.mainKeys": "no",
             "hw.audioInput": "no", "hw.camera.back": "none", "hw.camera.front": "none", "showDeviceFrame": "no",
             "image.sysdir.1": IMAGE + "/", "tag.id": "google_apis_playstore", "tag.display": "Google Play"}
    (folder / "config.ini").write_text("".join(f"{key}={value}\n" for key, value in lines.items()))


# ---- Pictures

def _smaller(png: bytes, limit: int) -> tuple[bytes, tuple[int, int]]:
    """The picture no longer than `limit` on a side, as a JPEG where Python can make one."""
    try:
        from PIL import Image
    except ImportError:
        return png, (int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big"))
    picture = Image.open(io.BytesIO(png)).convert("RGB")
    picture.thumbnail((limit, limit))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=72)
    return out.getvalue(), picture.size


def owner_picture() -> bytes:
    """The phone's screen as its own window would show it, for the owner alone. A bot's picture is Android's
    own screenshot, which is black on a password or payment page."""
    with tempfile.TemporaryDirectory() as folder:
        _adb("emu", "screenrecord", "screenshot", folder, timeout=10)
        for file in Path(folder).glob("*.png"):
            return file.read_bytes()
    raise PhoneError("The Android phone's screen couldn't be read")


def grab(limit: int, last: int | None = None) -> tuple[bytes | None, int, tuple[int, int]]:
    """For the app's live view: a picture, a mark of what's on it, and its size. None when nothing moved."""
    used()
    png = owner_picture()
    mark = zlib.crc32(png)
    if mark == last:
        return None, mark, (0, 0)
    small, size = _smaller(png, limit)
    return small, mark, size


def bot_picture(limit: int = 1200) -> str:
    """Android's own screenshot, as an address a model reads."""
    data, _ = _smaller(_adb("exec-out", "screencap", "-p"), limit)
    kind = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    return f"data:{kind};base64," + base64.b64encode(data).decode()


# ---- Touch and typing

def _spot(x, y) -> tuple[str, str]:
    """A place given as fractions of the screen, in the phone's own points."""
    inside = lambda value: min(1.0, max(0.0, float(value or 0)))
    return str(round(inside(x) * (WIDTH - 1))), str(round(inside(y) * (HEIGHT - 1)))


def type_text(text: str) -> None:
    """Types into the field in use. Sent on the shell's input, never its command line, where any program on
    the computer could read it."""
    lines = text[:4000].split("\n")
    for number, line in enumerate(lines):
        if number:
            press("enter")
        if line.isascii():
            line = "".join(letter for letter in line if letter.isprintable())
            if line:
                _adb("shell", 'IFS= read -r said; input text "$said"', data=line.encode() + b"\n")
        else:
            raise PhoneError("The phone takes plain letters, numbers and signs from here. Use its own keyboard for the rest.")


def press(key: str) -> None:
    if key not in KEYS:
        raise PhoneError("Unknown key")
    _adb("shell", "input", "keyevent", str(KEYS[key]))


def act(fields: dict) -> None:
    """The owner's touches, placed by fractions of the picture. Only what's listed here."""
    used()
    kind = fields.get("kind")
    if kind == "tap":
        _adb("shell", "input", "tap", *_spot(fields.get("x"), fields.get("y")))
    elif kind == "hold":
        at = _spot(fields.get("x"), fields.get("y"))
        _adb("shell", "input", "swipe", *at, *at, "700")
    elif kind == "swipe":
        long = min(1500, max(60, int(fields.get("ms") or 250)))
        _adb("shell", "input", "swipe", *_spot(fields.get("x"), fields.get("y")), *_spot(fields.get("x2"), fields.get("y2")), str(long))
    elif kind == "text":
        type_text(str(fields.get("text") or ""))
    elif kind == "key":
        press(str(fields.get("key") or ""))
    else:
        raise PhoneError("Unknown input")


# ---- What's on the screen, for a bot

def _box(text) -> tuple[int, int, int, int] | None:
    found = re.fullmatch(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", str(text or ""))
    return tuple(int(part) for part in found.groups()) if found else None


def _inside(inner, outer) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def read_layout(windows: list) -> dict:
    """What `android layout --flat` gave, as a numbered list a bot can point at. A button with no words of its
    own takes the words inside it."""
    app, items = "", []
    for window in windows if isinstance(windows, list) else []:
        # The keyboard and the clock along the top aren't what a bot is there for.
        if window.get("type") == "INPUT_METHOD":
            continue
        frame = _box(window.get("bounds"))
        if window.get("package") == "com.android.systemui" and frame and frame[3] - frame[1] < 200:
            continue
        if window.get("focused") or window.get("active") or not app:
            app = str(window.get("package") or app)
        seen = []
        for part in window.get("content") or []:
            box = _box(part.get("bounds"))
            if not box or box[2] <= box[0] or box[3] <= box[1]:
                continue
            words = " ".join(str(part.get("text") or part.get("content-desc") or "").split())
            doing = {str(one).upper() for one in part.get("interactions") or []}
            seen.append({"box": box, "words": words, "own": bool(words), "tap": bool(doing & {"CLICKABLE", "CHECKABLE"}),
                         "scroll": "SCROLLABLE" in doing, "field": "EditText" in str(part.get("class") or ""),
                         "id": str(part.get("resource-id") or "").rsplit("/", 1)[-1]})
        for one in seen:
            if (one["tap"] or one["field"]) and not one["words"]:
                inner = [other["words"] for other in seen if other is not one and other["own"] and _inside(other["box"], one["box"])]
                one["words"] = " · ".join(dict.fromkeys(inner))[:160] or one["id"].replace("_", " ")
        for one in seen:
            # Words already said by the button around them aren't listed twice.
            if one["words"] and (one["tap"] or one["field"] or one["scroll"] or not any(
                    other["tap"] and one["words"] in other["words"] and _inside(one["box"], other["box"]) for other in seen if other is not one)):
                items.append(one)
            elif one["tap"]:
                items.append(one)
    return {"app": app, "items": items[:150]}


def look() -> dict:
    used()
    if not serial():
        raise PhoneError("The Android phone is off")
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "layout.json"
        _run([_tool("android"), "layout", "--no-idle", "--flat", f"--device={serial()}", "-o", str(out)], 40)
        try:
            return read_layout(json.loads(out.read_text()))
        except (OSError, ValueError):
            raise PhoneError("What's on the phone's screen couldn't be read") from None


def written(screen: dict) -> str:
    """The screen as lines: a number to point at, the words, and what can be done there."""
    lines = []
    for number, one in enumerate(screen["items"], 1):
        kind = "field" if one["field"] else "tap" if one["tap"] else "scrolls" if one["scroll"] else ""
        at = f"{(one['box'][0] + one['box'][2]) / 2 / WIDTH:.2f},{(one['box'][1] + one['box'][3]) / 2 / HEIGHT:.2f}"
        lines.append(f"{number}. {one['words'][:160] or '(no words)'}" + (f" [{kind}]" if kind else "") + f" @{at}")
    return "\n".join(lines) or "Nothing on this screen has words. Ask for a picture."


def words_at(screen: dict, x: float, y: float) -> str:
    """What's under a place on the screen: the words of the smallest thing there that can be tapped, else of
    the smallest thing there."""
    px, py = x * WIDTH, y * HEIGHT
    under = [one for one in screen.get("items") or [] if one["words"]
             and one["box"][0] <= px <= one["box"][2] and one["box"][1] <= py <= one["box"][3]]
    under.sort(key=lambda one: (not one["tap"], (one["box"][2] - one["box"][0]) * (one["box"][3] - one["box"][1])))
    return under[0]["words"] if under else ""


def secret_field() -> bool:
    """Whether the field in use is for a password, by what Android's keyboard is told about it."""
    said = _adb("shell", "dumpsys", "input_method", timeout=10).decode(errors="replace")
    found = re.search(r"curEditorInfo:\s*\n\s*inputType=0x([0-9a-f]+)", said) or re.search(r"inputType=0x([0-9a-f]+)", said)
    kind = int(found.group(1), 16) if found else 0
    # Text: password, visible password and web password. Numbers: a PIN.
    return (kind & 0xF == 1 and kind & 0xFF0 in (0x80, 0x90, 0xE0)) or (kind & 0xF == 2 and kind & 0xFF0 == 0x10)


def apps() -> list[str]:
    """The apps added to the phone, and the few of its own a bot would use."""
    added = _adb("shell", "pm", "list", "packages", "-3").decode(errors="replace").split()
    return sorted(line.removeprefix("package:") for line in added) + ["com.android.vending", "com.android.chrome", "com.android.settings"]


def open_app(package: str) -> None:
    if not PACKAGE.fullmatch(package or ""):
        raise PhoneError("Name the app by its package, such as com.android.chrome. `apps` lists them.")
    found = _adb("shell", "cmd", "package", "resolve-activity", "--brief", "-c", "android.intent.category.LAUNCHER", package)
    screen = found.decode(errors="replace").split()[-1:] or [""]
    if not re.fullmatch(r"[\w.]+/[\w.$]+", screen[0]):
        raise PhoneError("That app isn't on the phone. `store` opens its page in the Play Store.")
    _adb("shell", "am", "start", "-n", "'" + screen[0] + "'")


def open_store(package: str) -> None:
    if not PACKAGE.fullmatch(package or ""):
        raise PhoneError("Name the app by its package, such as com.spotify.music.")
    _adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", f"market://details?id={package}", "com.android.vending")
