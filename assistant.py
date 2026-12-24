"""Voice assistant core with XDG/Omarchy app control and notifications.

Run with: python assistant.py          (microphone + keyboard)
          python assistant.py --text   (keyboard only)
Say "help" to hear the available commands, or "quit" to stop.
"""
from __future__ import annotations

import argparse
import asyncio
import configparser
import difflib
import json
import math
import os
import platform
import queue
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus

try:
    import speech_recognition as sr
except ImportError:
    sr = None

try:
    import edge_tts
except ImportError:
    edge_tts = None


def load_local_env() -> None:
    """Load simple KEY=VALUE settings from the project .env file.

    Existing process environment variables take precedence. This avoids a
    python-dotenv dependency while supporting the project configuration file.
    """
    env_path = Path(__file__).resolve().with_name(".env")
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    except OSError as error:
        print(f"(Couldn't read .env: {error})")
        return

    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or key in os.environ:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ[key] = value


load_local_env()

SYSTEM = platform.system()
SPEED = float(os.getenv("JULIA_SPEED", "1.4"))  # 1.0 is normal; higher is faster
WORK_DIR = tempfile.TemporaryDirectory(prefix="assistant-")

speaking = threading.Event()
speech_id = 0


# ---------------------------------------------------------------- audio & notifications

@lru_cache(maxsize=None)
def find_player() -> tuple[str, ...]:
    for command in (
        ("mpv", "--no-video", "--really-quiet"),
        ("ffplay", "-nodisp", "-autoexit", "-loglevel", "error"),
        ("afplay",),
        ("aplay", "-q"),
    ):
        if shutil.which(command[0]):
            return command
    return ()


@lru_cache(maxsize=1)
def find_notifier() -> tuple[str, ...]:
    if SYSTEM == "Darwin" and shutil.which("osascript"):
        return ("osascript",)
    if shutil.which("notify-send"):
        return ("notify-send", "-a", "Julia", "-t", "5000")
    return ()


def _spawn_detached(cmd: list[str]) -> None:
    subprocess.Popen(
        cmd,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def notify(message: str, title: str = "Julia") -> None:
    notifier = find_notifier()
    if not notifier:
        return
    try:
        if notifier[0] == "osascript":
            script = f"display notification {json.dumps(message)} with title {json.dumps(title)}"
            _spawn_detached(["osascript", "-e", script])
        else:
            _spawn_detached([*notifier, "--", title, message])
    except OSError:
        pass


_waves: subprocess.Popen | None = None
_waves_lock = threading.Lock()


def waves_python() -> str | None:
    """The GTK bindings usually live in the system Python, not in mise or a venv."""
    for python in (sys.executable, "/usr/bin/python3"):
        try:
            if subprocess.run([python, "-c", "import gi, cairo"], capture_output=True,
                              timeout=10).returncode == 0:
                return python
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def start_waves() -> None:
    """Start the edge glow overlay (Linux/Wayland only)."""
    global _waves
    script = Path(__file__).with_name("edge_waves.py")
    if SYSTEM != "Linux" or not os.environ.get("WAYLAND_DISPLAY") or not script.exists():
        return
    python = waves_python()
    if python is None:
        print("(Edge glow off: no Python here can load gi and cairo. See README.)")
        return
    try:
        _waves = subprocess.Popen([python, str(script)], stdin=subprocess.PIPE,
                                  text=True, start_new_session=True)
    except OSError as error:
        print(f"(Edge glow unavailable: {error})")


def set_waves(mode: str) -> None:
    with _waves_lock:
        if _waves is None or _waves.poll() is not None or _waves.stdin is None:
            return
        try:
            _waves.stdin.write(mode + "\n")
            _waves.stdin.flush()
        except OSError:
            pass


def listen_notification_reply(commands: queue.Queue, prompt: str = "Reply to Julia") -> None:
    """Listen for a `notify-send -A` reply action in the background."""
    if SYSTEM != "Linux" or not shutil.which("notify-send"):
        return

    def _worker() -> None:
        try:
            res = subprocess.run(
                ["notify-send", "-a", "Julia", "-A", "reply=Reply", "Julia", prompt],
                capture_output=True, text=True, timeout=20,
            )
            if res.returncode == 0 and res.stdout.strip() == "reply":
                commands.put(("notification", "help"))
        except (OSError, subprocess.SubprocessError):
            pass

    threading.Thread(target=_worker, daemon=True).start()


def play(path: Path, timeout: int = 30) -> bool:
    player = find_player()
    if not player or (player[0] == "aplay" and path.suffix != ".wav"):
        return False
    try:
        return subprocess.run(
            [*player, str(path)],
            timeout=timeout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@lru_cache(maxsize=1)
def beep_file() -> Path:
    path = Path(WORK_DIR.name) / "beep.wav"
    rate, count = 22050, 3528
    samples = [
        int(5000 * min(1.0, i / 500, (count - i) / 500) * math.sin(2 * math.pi * 880 * i / rate))
        for i in range(count)
    ]
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(struct.pack(f"<{count}h", *samples))
    return path


def beep() -> None:
    if SYSTEM == "Windows":
        import winsound
        getattr(winsound, "Beep")(880, 160)
    else:
        play(beep_file(), timeout=3)


@lru_cache(maxsize=1)
def local_voice():
    try:
        import pyttsx3
        engine = pyttsx3.init()
        engine.setProperty("rate", round(190 * SPEED))
        engine.setProperty("volume", 0.75)
        try:
            engine.setProperty("voice", "en-us+f3")
        except Exception:
            pass
        return engine
    except Exception:
        return None


def neural_speak(message: str) -> bool:
    if edge_tts is None or not find_player() or find_player()[0] == "aplay":
        return False
    path = Path(WORK_DIR.name) / "reply.mp3"
    try:
        voice = edge_tts.Communicate(message, voice="en-US-JennyNeural", rate=f"{round((SPEED - 1) * 100):+d}%", pitch="-2Hz")
        asyncio.run(asyncio.wait_for(voice.save(str(path)), timeout=10))
        return play(path)
    except Exception as error:
        print(f"(Neural voice unavailable: {error})")
        return False


PIPER_DIR = Path.home() / ".local/share/julia-voice"
PIPER_VOICE = os.getenv("JULIA_VOICE", "en_US-amy-medium")


def piper_speak(message: str) -> bool:
    """Natural offline voice. Piper runs from its own environment (see README)."""
    python = PIPER_DIR / "bin/python"
    if not python.exists() or not (PIPER_DIR / f"{PIPER_VOICE}.onnx").exists():
        return False
    path = Path(WORK_DIR.name) / "piper.wav"
    try:
        result = subprocess.run(
            [str(python), "-m", "piper", "-m", PIPER_VOICE, "--data-dir", str(PIPER_DIR),
             "--length-scale", f"{1 / SPEED:.2f}", "-f", str(path), "--", message],
            capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and play(path)


def speak(message: str) -> None:
    global speech_id
    print(f"Julia: {message}")
    notify(message)
    set_waves("say:" + json.dumps(message))
    set_waves("speaking")
    speech_id += 1
    speaking.set()
    try:
        if not neural_speak(message) and not piper_speak(message):
            engine = local_voice()
            if engine is not None:
                engine.say(message)
                engine.runAndWait()
    except Exception as error:
        print(f"(Couldn't play the voice reply: {error})")
    finally:
        speaking.clear()
        set_waves("idle")


# ---------------------------------------------------------------- input

def keyboard_worker(commands: queue.Queue) -> None:
    while True:
        try:
            text = input().strip()
        except (EOFError, KeyboardInterrupt):
            commands.put(("keyboard", "quit"))
            return
        commands.put(("keyboard", text))


def microphone_worker(commands: queue.Queue) -> None:
    if sr is None:
        print("(Microphone unavailable: speech_recognition is not installed. Typing still works.)")
        return

    recognizer = sr.Recognizer()
    wait_timeout_error = getattr(sr, "WaitTimeoutError")
    unknown_value_error = getattr(sr, "UnknownValueError")
    request_error = getattr(sr, "RequestError")
    recognize_google = getattr(recognizer, "recognize_google")

    calibrated = paused = False
    try:
        while True:
            if screen_locked():
                if not paused:
                    paused = True
                    set_waves("idle")
                    print("(Screen locked: microphone off.)")
                time.sleep(1.5)
                continue
            if paused:
                paused = False
                print("(Unlocked: listening again.)")
            # Leaving this block closes the microphone.
            with sr.Microphone() as source:
                if not calibrated:
                    recognizer.adjust_for_ambient_noise(source, duration=0.5)
                    calibrated = True
                need_beep = True
                while not screen_locked():
                    if speaking.is_set() or not commands.empty():
                        need_beep = True
                        time.sleep(0.1)
                        continue
                    if need_beep:
                        beep()
                        set_waves("listening")
                        print("Listening…")
                        need_beep = False
                    before = speech_id
                    try:
                        audio = recognizer.listen(source, timeout=5, phrase_time_limit=20)
                        if speaking.is_set() or speech_id != before:
                            continue
                        set_waves("idle")
                        if screen_locked():
                            break  # never upload audio recorded while locked
                        phrase = recognize_google(audio).strip()
                    except (wait_timeout_error, unknown_value_error):
                        set_waves("idle")
                        continue
                    except request_error as error:
                        print(f"(Voice recognition unavailable: {error})")
                        time.sleep(5)
                        continue
                    if phrase and speech_id == before:
                        print(f"You (voice): {phrase}")
                        commands.put(("voice", phrase))
                        need_beep = True
                        time.sleep(0.2)
    except (AttributeError, OSError) as error:
        print(f"(Microphone unavailable: {error}. Typing still works.)")


# ---------------------------------------------------------------- desktop apps (XDG / Omarchy)

@dataclass(frozen=True)
class DesktopApp:
    desktop_id: str
    name: str
    exec_cmd: str
    terminal: bool = False


def _xdg_app_dirs() -> tuple[Path, ...]:
    dirs: list[Path] = [
        Path.home() / ".local/share/applications",
        Path.home() / ".local/share/flatpak/exports/share/applications",
        Path("/var/lib/flatpak/exports/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
    ]
    for item in os.environ.get("XDG_DATA_DIRS", "").split(":"):
        if item.strip():
            dirs.append(Path(item.strip()) / "applications")
    seen: set[Path] = set()
    return tuple(d for d in dirs if not (d in seen or seen.add(d)))


def _clean_exec(exec_cmd: str) -> list[str]:
    try:
        tokens = shlex.split(exec_cmd)
    except ValueError:
        tokens = exec_cmd.split()
    return [t for t in tokens if not t.startswith("%")]


def _normalize(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.lower()).split())


def discover_desktop_apps() -> list[DesktopApp]:
    apps_by_id: dict[str, DesktopApp] = {}
    for base in _xdg_app_dirs():
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.desktop")):
            if path.name in apps_by_id:
                continue
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(path, encoding="utf-8")
            except (OSError, ValueError, configparser.Error):
                continue
            if not parser.has_section("Desktop Entry"):
                continue
            entry = parser["Desktop Entry"]
            if entry.get("Hidden", "false").lower() == "true":
                continue
            if entry.get("NoDisplay", "false").lower() == "true":
                continue
            if entry.get("Type", "Application") != "Application":
                continue
            try_exec = entry.get("TryExec", "").strip()
            if try_exec and not shutil.which(try_exec):
                continue
            name = entry.get("Name", "").strip()
            exec_cmd = entry.get("Exec", "").strip()
            if name and exec_cmd:
                terminal = entry.get("Terminal", "false").lower() == "true"
                apps_by_id[path.name] = DesktopApp(path.name, name, exec_cmd, terminal)
    return list(apps_by_id.values())


_APP_CACHE: tuple[float, list[DesktopApp]] = (0.0, [])


def get_desktop_apps(ttl: float = 300.0, force: bool = False) -> list[DesktopApp]:
    global _APP_CACHE
    now = time.monotonic()
    ts, apps = _APP_CACHE
    if force or not apps or (now - ts) > ttl:
        apps = discover_desktop_apps()
        _APP_CACHE = (now, apps)
    return apps


APP_ALIASES = {
    "whatsapp": "zapzap",
    "whats app": "zapzap",
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "chrome": "google chrome",
    "music": "cliamp",
}


# Spoken names for your default apps: the first command that exists wins.
DEFAULT_APPS = {
    "terminal": (["xdg-terminal-exec"],),
    "browser": (["omarchy-launch-browser"], ["omarchy", "launch", "browser"]),
    "editor": (["omarchy-launch-editor"], ["omarchy", "launch", "editor"]),
    "files": (["nautilus", "--new-window"],),
    "file manager": (["nautilus", "--new-window"],),
}
TERMINAL_APPS = {"nvim", "vim", "nano", "btop", "htop", "lazygit", "lazydocker", "yazi",
                 "cliamp", "impala", "bluetui", "wiremix"}


def _launch(cmd: list[str]) -> bool:
    """Start a program detached. It may run for hours, so never wait for it or kill it."""
    try:
        process = subprocess.Popen(cmd, start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    try:
        return process.wait(timeout=1.5) == 0  # quick exit: did it fail?
    except subprocess.TimeoutExpired:
        return True


def match_desktop_app(query: str, apps: list[DesktopApp]) -> DesktopApp | None:
    q = _normalize(query)
    if not q:
        return None
    q = APP_ALIASES.get(q, q)
    q_tokens = set(q.split())

    best_app: DesktopApp | None = None
    best_score = 0.0

    for app in apps:
        name_norm = _normalize(app.name)
        stem_norm = _normalize(app.desktop_id.removesuffix(".desktop").replace(".", " "))
        if not name_norm:
            continue
        joined = q.replace(" ", "")  # "whats app" should match "WhatsApp"
        if q == name_norm or q == stem_norm or joined == name_norm.replace(" ", ""):
            return app

        score = 0.0
        name_tokens = set(name_norm.split())
        if len(name_norm) >= 2 and re.search(rf"\b{re.escape(name_norm)}\b", q):
            score = max(score, 0.92)
        if len(q) >= 2 and re.search(rf"\b{re.escape(q)}\b", name_norm):
            score = max(score, 0.90)
        if q_tokens and name_tokens:
            score = max(score, (len(q_tokens & name_tokens) / len(q_tokens | name_tokens)) * 0.88)
        if abs(len(q) - len(name_norm)) <= max(4, len(q) // 2):
            ratio = difflib.SequenceMatcher(None, q, name_norm).ratio()
            if ratio >= 0.75:
                score = max(score, ratio * 0.85)
        if score > best_score:
            best_score = score
            best_app = app

    return best_app if best_score >= 0.60 else None


# ---------------------------------------------------------------- commands

def open_app(name: str) -> None:
    cleaned = name.strip().rstrip(".!?")
    target = APP_ALIASES.get(_normalize(cleaned), cleaned)
    try:
        if SYSTEM == "Darwin":
            ok = subprocess.run(["open", "-a", target]).returncode == 0
            label = target
        elif SYSTEM == "Windows":
            os.startfile(target)  # type: ignore[attr-defined]
            ok = True
            label = target
        else:
            label, ok = target, False
            for cmd in DEFAULT_APPS.get(_normalize(target), ()):
                if shutil.which(cmd[0]) and _launch(cmd):
                    ok = True
                    break
            app = None
            if not ok:
                app = (match_desktop_app(target, get_desktop_apps())
                       or match_desktop_app(target, get_desktop_apps(force=True)))
            if app is not None:
                label = app.name
                for launcher in (["uwsm-app", "--"], ["gtk-launch"]):
                    if shutil.which(launcher[0]) and _launch([*launcher, app.desktop_id]):
                        ok = True
                        break
                if not ok:
                    cmd = _clean_exec(app.exec_cmd)
                    if app.terminal:
                        cmd = ["xdg-terminal-exec", *cmd]
                    ok = bool(cmd) and _launch(cmd)
            if not ok:
                slug = _normalize(target).replace(" ", "-")
                exe = shutil.which(target) or shutil.which(slug)
                if exe:
                    in_terminal = Path(exe).name in TERMINAL_APPS
                    ok = _launch(["xdg-terminal-exec", exe] if in_terminal else [exe])
        speak(f"Opening {label}." if ok else f"I couldn't find {cleaned}.")
    except (OSError, subprocess.SubprocessError) as error:
        speak(f"I couldn't open {cleaned}: {error}")


# Wrappers and system processes that must never be killed by name.
PROTECTED = {"env", "flatpak", "sh", "bash", "zsh", "fish", "python", "python3", "systemd",
             "uwsm", "uwsm-app", "gtk-launch", "xdg-terminal-exec", "hyprland", "julia"}
PROCESS_NAMES = {"google chrome": "chrome", "visual studio code": "code"}


def _candidate_process_names(name: str, app: DesktopApp | None) -> list[str]:
    """Exact process names to try. Linux truncates them to 15 characters."""
    norm = _normalize(name)
    target = _normalize(APP_ALIASES.get(norm, norm))
    names: list[str] = []
    if app is not None:
        command = [t for t in _clean_exec(app.exec_cmd) if "=" not in t]
        if command and Path(command[0]).name == "env":
            command = command[1:]
        if command:
            base = Path(command[0]).name
            if base.startswith("omarchy") or base.lower() in PROTECTED:
                return []  # a launcher or web app: its process name isn't the app
            names.append(base)
        names.append(app.desktop_id.removesuffix(".desktop").split(".")[-1].lower())
    names += [PROCESS_NAMES.get(target, target).replace(" ", "-"), norm.replace(" ", "-")]
    return list(dict.fromkeys(
        n[:15] for n in names if len(n) >= 2 and n.lower() not in PROTECTED))


def _own_processes() -> set[int]:
    """Julia and its parents, so she never closes the terminal she runs in."""
    pids, pid = set(), os.getpid()
    while pid > 1 and pid not in pids:
        pids.add(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return pids


def _window_matches(window: dict, query: str) -> bool:
    joined = query.replace(" ", "")
    for field in ("class", "initialClass"):
        cls = str(window.get(field, "")).lower()
        if not cls:
            continue
        if joined in (_normalize(cls).replace(" ", ""), _normalize(cls.split(".")[-1]).replace(" ", "")):
            return True
        # Web apps look like chrome-web.whatsapp.com__-Default
        if cls.startswith(("chrome-", "brave-")) and len(joined) >= 4 and joined in cls:
            return True
    return False


def close_windows(query: str) -> int:
    """Politely close matching Hyprland windows. Returns how many were asked to close."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or not shutil.which("hyprctl"):
        return 0

    def hyprctl(*args: str) -> str:
        result = subprocess.run(["hyprctl", *args], capture_output=True, text=True,
                                timeout=5)
        stdout = result.stdout
        return stdout.strip() if isinstance(stdout, str) else ""

    try:
        if query in ("this", "window", "this window"):
            raw = hyprctl("activewindow", "-j")
            active = json.loads(raw) if raw else {}
            windows = [active] if isinstance(active, dict) else []
        else:
            raw = hyprctl("clients", "-j")
            clients = json.loads(raw) if raw else []
            if not isinstance(clients, list):
                return 0
            windows = [w for w in clients
                       if isinstance(w, dict) and _window_matches(w, query)]
        mine, closed = _own_processes(), 0
        for window in windows:
            address = window.get("address")
            if not address or window.get("pid") in mine:
                continue
            # Newer Hyprland takes Lua; older versions take the classic form.
            lua = f'hl.dsp.window.close({{ window = "address:{address}" }})'
            if (hyprctl("dispatch", lua) == "ok"
                    or hyprctl("dispatch", "closewindow", f"address:{address}") == "ok"):
                closed += 1
        return closed
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def _window_queries(cleaned: str, target: str, app: DesktopApp | None) -> list[str]:
    """Every name a window of this app might use as its class."""
    said = _normalize(cleaned)
    queries = [said, _normalize(target)]
    if app is not None:
        queries.append(_normalize(app.name))
    queries += [_normalize(n) for n in _candidate_process_names(target, app)]
    if said == "terminal":
        queries += ["ghostty", "alacritty", "kitty", "foot"]
    if said == "files":
        queries.append("nautilus")
    if said == "browser" and shutil.which("xdg-settings"):
        try:
            default = subprocess.run(["xdg-settings", "get", "default-web-browser"],
                                     capture_output=True, text=True, timeout=5).stdout.strip()
            stem = default.removesuffix(".desktop")
            queries += [_normalize(stem), _normalize(stem.split(".")[-1])]
        except (OSError, subprocess.SubprocessError):
            pass
    return [q for q in dict.fromkeys(queries) if q]


def show_open_windows() -> None:
    """Print window classes, to see why a close didn't match."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        print("(Not inside a Hyprland session: HYPRLAND_INSTANCE_SIGNATURE is missing.)")
        return
    try:
        result = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True,
                                text=True, timeout=5)
        stdout = result.stdout
        if not isinstance(stdout, str) or not stdout.strip():
            print("(Couldn't list windows: hyprctl returned no data.)")
            return
        clients = json.loads(stdout)
        if not isinstance(clients, list):
            print("(Couldn't list windows: hyprctl returned unexpected data.)")
            return
        classes = sorted({str(w.get("class")) for w in clients
                          if isinstance(w, dict)})
        print("Open window classes:", ", ".join(classes))
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(f"(Couldn't list windows: {error})")


def close_app(name: str) -> None:
    cleaned = re.sub(r"^(?:the|my)\s+", "", name.strip().rstrip(".!?"), flags=re.I)
    target = APP_ALIASES.get(_normalize(cleaned), cleaned)
    try:
        if SYSTEM in ("Darwin", "Windows"):
            if SYSTEM == "Darwin":
                cmd = ["osascript", "-e", f"quit app {json.dumps(target)}"]
            else:
                exe = target if target.lower().endswith(".exe") else f"{target}.exe"
                cmd = ["taskkill", "/IM", exe]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            speak(f"Closing {target}." if res.returncode == 0 else f"I couldn't close {cleaned}.")
            return

        app = match_desktop_app(target, get_desktop_apps())
        label = app.name if app is not None else target
        if any(close_windows(q) for q in _window_queries(cleaned, target, app)):
            speak(f"Closing {label}.")
            return
        names = _candidate_process_names(target, app)
        if not names or not shutil.which("pkill"):
            show_open_windows()
            speak(f"I couldn't find a window for {label}.")
            return

        quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "timeout": 5}
        mine = ["-u", str(os.getuid())]
        # Exact names only, and a polite SIGTERM so the app can save its work.
        closed = [n for n in names
                  if subprocess.run(["pkill", *mine, "-x", re.escape(n)], **quiet).returncode == 0]
        if not closed:
            show_open_windows()
            speak(f"{label} doesn't appear to be running.")
            return
        time.sleep(1.5)
        alive = any(subprocess.run(["pgrep", *mine, "-x", re.escape(n)], **quiet).returncode == 0
                    for n in closed)
        speak(f"{label} is still running. It may be asking you to save." if alive
              else f"Closed {label}.")
    except (OSError, subprocess.SubprocessError) as error:
        speak(f"I couldn't close {cleaned}: {error}")


_lock_sent_at = float("-inf")  # covers the second before the lock screen appears


def screen_locked() -> bool:
    """True while the screen is locked, so the microphone can be switched off."""
    if time.monotonic() - _lock_sent_at < 5:
        return True
    if SYSTEM != "Linux":
        return False

    def run(cmd: list[str]) -> tuple[int | None, str]:
        if not shutil.which(cmd[0]):
            return None, ""
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
            return result.returncode, result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None, ""

    # Ask the compositor first: the shell's own flag can stay stuck after unlock.
    code, _ = run(["omarchy-hyprland-session-locked"])
    if code in (0, 1):
        return code == 0
    if run(["pgrep", "-x", "hyprlock|swaylock"])[0] == 0:
        return True
    return run(["omarchy-shell", "lock", "isLocked"])[1] == "true"


def lock_laptop() -> bool:
    """Lock the screen. Returns True only if a lock command actually worked."""
    if SYSTEM == "Darwin":
        candidates = (["pmset", "displaysleepnow"],)
    elif SYSTEM == "Windows":
        candidates = (["rundll32.exe", "user32.dll,LockWorkStation"],)
    else:
        # Omarchy's own lock first; try the next one if a command fails.
        candidates = (["omarchy-system-lock"], ["omarchy", "system", "lock"],
                      ["omarchy-lock-screen"], ["hyprlock"], ["swaylock"],
                      ["loginctl", "lock-session"])
    for cmd in candidates:
        if shutil.which(cmd[0]) and _launch(cmd):
            return True
    speak("I couldn't lock the laptop.")
    return False


def close_laptop() -> None:
    try:
        if SYSTEM == "Darwin":
            cmd = ["shutdown", "-h", "now"]
        elif SYSTEM == "Windows":
            cmd = ["shutdown", "/s", "/t", "0"]
        elif shutil.which("systemctl"):
            cmd = ["systemctl", "poweroff"]
        elif shutil.which("loginctl"):
            cmd = ["loginctl", "poweroff"]
        else:
            speak("No poweroff command found.")
            return
        speak("Shutting down the laptop.")
        subprocess.Popen(cmd, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as error:
        speak(f"Couldn't shut down the laptop: {error}")


def run_shell_command(command: str) -> None:
    try:
        result = subprocess.run(command, shell=True, text=True, errors="replace",
                                capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    except subprocess.TimeoutExpired:
        speak("The command ran for over a minute, so I stopped it.")
        return
    except OSError as error:
        speak(f"I couldn't run that command: {error}")
        return
    for output in (result.stdout, result.stderr):
        if output.strip():
            print(output.rstrip())
    speak(f"Command finished with exit code {result.returncode}.")


HELP = ("Ask for the time, say hello, say GG to lock the laptop, open or close an app, "
        "close laptop, open YouTube, open VS Code, open music, search Google, or run command. Say quit to exit.")


RUN_PATTERN = r"(?:run|execute)(?:\s+the)?(?:\s+command)?\s+(.+)"


def spoken_to_shell(text: str) -> str:
    """Turn dictated words into shell text, e.g. "L S dash L A" -> "ls -la"."""
    words = text.rstrip(".!?").lower().split()
    letters = 0
    while letters < len(words) and len(words[letters]) == 1 and words[letters].isalpha():
        letters += 1
    if letters > 1:
        words[:letters] = ["".join(words[:letters])]

    out: list[str] = []
    prefix, join = "", False
    for word in words:
        if word == "dash":
            prefix += "-"
        elif word in ("dot", "slash", "underscore"):
            mark = {"dot": ".", "slash": "/", "underscore": "_"}[word]
            # Attach to the previous word unless that word is the command or an option.
            if not prefix and len(out) > 1 and not out[-1].startswith("-") and out[-1] != "|":
                prefix = out.pop()
            prefix += mark
            join = True
        elif word == "pipe":
            out.append("|")
        elif word == "tilde":
            prefix, join = prefix + "~", True
        else:
            # "dash l a" means -la
            if (not join and len(word) == 1 and out and out[-1].startswith("-")
                    and not out[-1].startswith("--") and not prefix):
                out[-1] += word
            else:
                out.append(prefix + word)
            prefix, join = "", False
    if prefix:
        out.append(prefix)
    return " ".join(out)


LOCK_PHRASES = {"gg", "g g", "gee gee", "jeejee", "gigi", "good night", "goodnight",
                "good night julia", "lock", "lock laptop", "lock the laptop", "lock my laptop",
                "lock screen", "lock the screen"}
QUIT_PHRASES = {"quit", "exit", "stop", "goodbye", "good bye", "bye", "bye bye",
                "quit julia", "close julia", "goodbye julia", "stop julia"}
# Safe to obey by voice even without saying her name first.
NO_NAME_PHRASES = LOCK_PHRASES | {"goodbye", "good bye", "bye bye"}


class Assistant:
    def __init__(self) -> None:
        self.pending: str | None = None
        self.pending_action: str | None = None

    def say_goodbye(self) -> bool:
        """Say goodbye and return False, which stops the assistant."""
        watchdog = threading.Timer(8, shutdown)  # exit even if the audio hangs
        watchdog.daemon = True
        watchdog.start()
        speak("Goodbye Master!")
        return False

    def handle(self, source: str, command: str) -> bool:
        text = command.strip()
        key = " ".join(re.sub(r"[^a-z0-9 ]", "", text.lower()).split())

        if self.pending_action == "shutdown":
            if source != "keyboard":
                print("(Type yes to shut down the laptop, or anything else to cancel.)")
                return True
            self.pending_action = None
            if key in {"yes", "confirm"}:
                close_laptop()
                return False
            speak("Shutdown cancelled.")
            return True

        if self.pending is not None:
            if source != "keyboard":
                print("(Type yes to run it, or anything else to cancel.)")
                return True
            pending, self.pending = self.pending, None
            if key == "yes":
                run_shell_command(pending)
                return True
            speak("Cancelled.")
            if key == "no":
                return True

        if not text:
            return True
        if key in QUIT_PHRASES:
            return self.say_goodbye()
        if key in LOCK_PHRASES:
            if lock_laptop():
                global _lock_sent_at
                _lock_sent_at = time.monotonic()
                speak("Good night Master. I'll stop listening until you unlock.")
            return True

        if match := re.match(RUN_PATTERN, text, re.I):
            # Speech recognition adds capitals that break shell commands.
            self.pending = spoken_to_shell(match[1]) if source == "voice" else match[1]
            print(f"About to run: {self.pending}")
            speak("Type yes to confirm.")
        elif key in {"close laptop", "shut down laptop", "shutdown laptop",
                     "turn off laptop", "power off laptop", "shut down", "power off"}:
            self.pending_action = "shutdown"
            print("About to power off the laptop.")
            speak("Type yes to confirm shutting down the laptop.")
        elif match := re.match(r"(?:search(?:\s+google)?\s+for|google)\s+(.+)", text, re.I):
            query = match[1].rstrip(".!?")
            speak(f"Searching for {query}.")
            webbrowser.open("https://www.google.com/search?q=" + quote_plus(query))
        elif match := re.match(r"(?:close|quit|kill)\s+(?:app\s+)?(.+)", text, re.I):
            close_app(match[1].rstrip(".!?"))
        elif key in {"open vscode", "open vs code", "open visual studio code"}:
            open_app("code")
        elif key == "open youtube":
            if SYSTEM not in ("Darwin", "Windows") and match_desktop_app("youtube", get_desktop_apps()):
                open_app("youtube")
            else:
                speak("Opening YouTube.")
                webbrowser.open("https://www.youtube.com")
        elif match := re.match(r"open app\s+(.+)", text, re.I):
            open_app(match[1].rstrip(".!?"))
        elif match := re.match(r"(?:open|launch|start)\s+(.+)", text, re.I):
            open_app(match[1].rstrip(".!?"))
        elif key in {"help", "help me"}:
            speak(HELP)
        elif key in {"time", "the time", "what time is it", "whats the time",
                     "what is the time", "tell me the time"}:
            speak(f"It is {datetime.now():%I:%M %p}.")
        elif set(key.split()) & {"hello", "hi", "hey"}:
            speak("Hello! What can I do for you Master Billion?")
        elif set(key.split()) & {"good morning", "good morning julia", "goodmorning"}:
            speak("Hello! What can I do for you Master Billion?")

        else:
            speak("I don't know that one yet. Say help to hear what I can do.")
        return True


def shutdown() -> None:
    try:
        WORK_DIR.cleanup()
    finally:
        sys.stdout.flush()
        os._exit(0)


def main() -> None:
    parser = argparse.ArgumentParser(description="Julia voice assistant")
    parser.add_argument("--text", action="store_true", help="keyboard only")
    args = parser.parse_args()

    start_waves()
    speak("Hi Master! I'm Julia. Say help to get started.")
    commands: queue.Queue = queue.Queue()
    listen_notification_reply(commands)
    threading.Thread(target=keyboard_worker, args=(commands,), daemon=True).start()
    if sr is not None and not args.text:
        threading.Thread(target=microphone_worker, args=(commands,), daemon=True).start()
    else:
        print("Type your commands.")

    assistant = Assistant()
    while True:
        try:
            if not assistant.handle(*commands.get()):
                break
        except KeyboardInterrupt:
            break
        except Exception as error:
            print(f"Something went wrong: {error}")
    shutdown()


if __name__ == "__main__":
    main()