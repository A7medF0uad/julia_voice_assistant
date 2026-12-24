"""Julia layer on top of assistant.py. Run: python julia.py [--text]"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import assistant as a

CITY = os.getenv("JULIA_CITY", "Alexandria")
MODEL = os.getenv("JULIA_MODEL", "llama3.2:1b")
KEEP_ALIVE = "30m"  # how long the model stays in RAM
NOTES = Path.home() / ".julia_notes.txt"
OMARCHY_BIN = Path.home() / "omarchy/bin/omarchy"

# Keep notes saved under the old name.
_OLD_NOTES = Path.home() / ".jarvis_notes.txt"
if _OLD_NOTES.exists() and not NOTES.exists():
    _OLD_NOTES.rename(NOTES)

_lock = threading.RLock()
_speak = a.speak


def speak(message: str) -> None:
    with _lock:
        _speak(message)


a.speak = speak
a.HELP = ("Try: status, weather, briefing, set a timer for 5 minutes, note buy milk, "
          "read my notes, copy <text>, refresh apps, GG (lock), close laptop, open Firefox, or ask me a question.")


def weather() -> str:
    try:
        url = f"https://wttr.in/{a.quote_plus(CITY)}?format=%C,+%t&m"
        request = urllib.request.Request(url, headers={"User-Agent": "curl"})
        with urllib.request.urlopen(request, timeout=8) as reply:
            return f"Weather in {CITY}: {reply.read().decode().strip()}."
    except OSError:
        return "I couldn't get the weather."


def status() -> str:
    disk = shutil.disk_usage(Path.home())
    parts = [f"{disk.free / 1e9:.0f} gigabytes free"]
    for battery in Path("/sys/class/power_supply").glob("BAT*"):
        try:
            parts.append(f"battery at {(battery / 'capacity').read_text().strip()} percent")
        except OSError:
            pass
    if hasattr(os, "getloadavg"):
        parts.append(f"load {os.getloadavg()[0]:.1f}")
    return "System status: " + ", ".join(parts) + "."


def copy_to_clipboard(text: str) -> bool:
    wl_copy = shutil.which("wl-copy")
    if not wl_copy:
        return False
    try:
        return subprocess.run([wl_copy], input=text, text=True, timeout=5).returncode == 0
    except OSError:
        return False


def insert_text(text: str) -> bool:
    """Type text into whichever window has keyboard focus (Wayland, via wtype)."""
    wtype = shutil.which("wtype")
    if not wtype:
        return False
    try:
        return subprocess.run([wtype, "--", text], timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


TERMINALS = ("ghostty", "alacritty", "kitty", "foot")
COUNTS = {"one": 1, "two": 2, "to": 2, "too": 2, "three": 3, "four": 4, "for": 4, "five": 5,
          "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def focused_terminal() -> bool:
    try:
        out = subprocess.run(["hyprctl", "activewindow", "-j"], capture_output=True,
                             text=True, timeout=5).stdout
        cls = str(json.loads(out).get("class", "")).lower()
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return False
    return any(name in cls for name in TERMINALS)


def delete_words(count: int) -> bool:
    """Ctrl+Backspace in apps, Ctrl+W in terminals (where it can't close a tab)."""
    wtype = shutil.which("wtype")
    if not wtype:
        return False
    key = "w" if focused_terminal() else "BackSpace"
    try:
        return all(subprocess.run([wtype, "-M", "ctrl", "-k", key, "-m", "ctrl"],
                                  timeout=5).returncode == 0 for _ in range(count))
    except (OSError, subprocess.SubprocessError):
        return False


def run_shell_command(command: str) -> None:
    try:
        result = subprocess.run(
            command, shell=True, text=True, errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, timeout=60,
        )
    except subprocess.TimeoutExpired:
        a.speak("The command ran for over a minute, so I stopped it.")
        return
    except OSError as error:
        a.speak(f"I couldn't run that command: {error}")
        return
    output = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", result.stdout).strip()
    if output:
        print(output)
    spoken = "\n".join(output.splitlines()[:5])[:300]
    if not output:
        spoken = "There was no output."
    elif spoken != output:
        spoken += "\nThe rest is on screen."
    a.speak(f"Exit code {result.returncode}. {spoken}")


a.run_shell_command = run_shell_command


def ollama_request(endpoint: str, payload: dict) -> urllib.request.Request:
    return urllib.request.Request(f"http://localhost:11434/api/{endpoint}",
                                  data=json.dumps(payload).encode(),
                                  headers={"Content-Type": "application/json"})


def warm_up() -> None:
    """Load the model now so the first question doesn't wait for it."""
    try:
        request = ollama_request("generate", {"model": MODEL, "keep_alive": KEEP_ALIVE,
                                              "options": {"num_ctx": 1024}})
        with urllib.request.urlopen(request, timeout=120) as reply:
            reply.read()
    except OSError:
        pass  # Ollama isn't running; questions will say so


# Ways speech recognition may write her name. Add any you see after "You (voice):".
NAMES = ("julia", "julie", "julio", "juliet", "julian", "juliya", "jullia", "julya",
         "julias", "yulia", "giulia", "jolia", "joolia", "julea","John","June","dummy","dumb","idiot","Joel","Julius","Julien","jewel","Juliette")


def fix_name(text: str) -> str:
    """Rewrite a misheard name to "Julia", only where a name is expected."""
    names = "|".join(NAMES)
    greeting = r"(?:(?:hey|ok|okay|hi)[ ,]+)"
    fixed = re.sub(rf"^({greeting}?)(?:{names})\b", r"\1julia", text, flags=re.I)
    if fixed == text:  # "July" is a normal word, so require a greeting before it
        fixed = re.sub(rf"^({greeting})july\b", r"\1julia", text, flags=re.I)
    last = re.search(rf"[ ,]+(?:{names})[.!?]*$", fixed, re.I)
    if last:  # name at the end: only for goodbye and lock phrases
        before = " ".join(re.sub(r"[^a-z0-9 ]", "", fixed[:last.start()].lower()).split())
        if before in a.LOCK_PHRASES | a.QUIT_PHRASES:
            fixed = fixed[:last.start()] + " julia"
    return fixed


class Julia(a.Assistant):
    def __init__(self) -> None:
        super().__init__()
        self.history: list[dict] = []
        self.asked_at = 0.0

    def ask_model(self, question: str) -> None:
        """Stream the answer and speak each sentence as soon as it is complete."""
        self.history.append({"role": "user", "content": question})
        system = {"role": "system", "content":
                  "You are Julia, a concise assistant. Answer in one or two short sentences."}
        request = ollama_request("chat", {
            "model": MODEL, "stream": True, "keep_alive": KEEP_ALIVE,
            "messages": [system, *self.history[-5:]],
            "options": {"num_predict": 80, "num_ctx": 1024},
        })
        answer, waiting = "", ""
        try:
            with urllib.request.urlopen(request, timeout=90) as reply:
                for line in reply:
                    piece = json.loads(line)["message"]["content"]
                    answer += piece
                    waiting += piece
                    *ready, waiting = re.split(r"(?<=[.!?])\s+", waiting)
                    for sentence in ready:
                        a.speak(sentence.strip())
            if waiting.strip():
                a.speak(waiting.strip())
        except (OSError, KeyError, ValueError):
            if not answer:
                self.history.pop()
                a.speak("My local brain is offline. Start Ollama and pull the model.")
                return
        self.history.append({"role": "assistant", "content": answer.strip()})

    def handle(self, source: str, command: str) -> bool:
        text = command.strip()
        if source == "voice":
            text = fix_name(text)
        if self.pending_action == "shutdown":
            return super().handle(source, text)

        if self.pending is not None:
            if time.monotonic() - self.asked_at > 30:
                self.pending = None
                a.speak("Confirmation expired.")
                if re.search(r"\b(yes|confirm)\b", text, re.I):
                    return True
            else:
                return self.confirm(source, text)

        match = re.match(r"(?:(?:hey|ok|okay|hi)[ ,]+)?julia\b[ ,.!?]*", text, re.I)
        # "Goodbye", "GG" or "lock the screen" work with her name first, last or not at all.
        bare = text[match.end():] if match else re.sub(r"[ ,]+julia[.!?]*$", "", text, flags=re.I)
        phrase = " ".join(re.sub(r"[^a-z0-9 ]", "", bare.lower()).split())
        allowed = a.LOCK_PHRASES | a.QUIT_PHRASES
        if phrase in allowed and (match or bare != text or phrase in a.NO_NAME_PHRASES
                                  or source != "voice"):
            return super().handle(source, phrase)
        if source == "voice" and not match:
            return True
        if match:
            text = text[match.end():].strip()
            if not text:
                a.speak("Yes?")
                return True

        clean = text.rstrip(".!?")
        key = clean.lower()

        if m := re.fullmatch(r"back ?space(?: (\w+))?(?: words?| times?)?", key):
            count = 1 if m[1] is None else COUNTS.get(m[1]) or (int(m[1]) if m[1].isdigit() else 0)
            if not 1 <= count <= 20:
                a.speak("Say backspace, or backspace followed by a number up to 20.")
            elif not delete_words(count):
                a.speak("I couldn't delete that. Check that wtype is installed.")
            return True

        # First, so dictated words are never treated as commands.
        if m := re.match(r"(?:insert|type)\b[ ,:]*(.+)", text, re.I):
            if insert_text(m[1]):
                print(f"(Inserted: {m[1]})")
            else:
                a.speak("I couldn't type that. Check that wtype is installed.")
            return True

        if key in {"status", "system status"}:
            a.speak(status())
        elif key in {"weather", "what's the weather", "how's the weather"}:
            a.speak(weather())
        elif key in {"briefing", "good morning"}:
            a.speak(f"It is {datetime.now():%A, %I:%M %p}. {weather()} {status()}")
        elif key in {"refresh apps", "reload apps", "rescan apps"}:
            apps = a.get_desktop_apps(force=True)
            a.speak(f"Indexed {len(apps)} desktop apps.")
        elif key == "list apps":
            names = sorted(app.name for app in a.get_desktop_apps(force=True))
            print("\n".join(names))
            a.speak(f"I found {len(names)} apps. They're listed on screen.")
        elif key in {"open menu", "omarchy menu"}:
            omarchy_cmd = shutil.which("omarchy") or (str(OMARCHY_BIN) if OMARCHY_BIN.exists() else None)
            if omarchy_cmd:
                a._spawn_detached([omarchy_cmd, "menu"])
                a.speak("Opening Omarchy menu.")
            else:
                a.speak("Omarchy CLI is not available.")
        elif m := re.match(r"copy\s+(.+)", clean, re.I):
            a.speak("Copied to clipboard." if copy_to_clipboard(m[1]) else "Clipboard tool is not available.")
        elif m := re.match(r"(?:set )?(?:a )?timer (?:for )?(\d+) (second|minute|hour)s?$", key):
            seconds = int(m[1]) * {"second": 1, "minute": 60, "hour": 3600}[m[2]]
            timer = threading.Timer(seconds, lambda: a.speak("Your timer is done."))
            timer.daemon = True
            timer.start()
            a.speak(f"Timer set for {m[1]} {m[2]}{'' if m[1] == '1' else 's'}.")
        elif m := re.match(r"(?:take a )?note[ :]+(.+)", clean, re.I):
            with NOTES.open("a", encoding="utf-8") as file:
                file.write(m[1] + "\n")
            a.speak("Noted.")
        elif key in {"read my notes", "read notes"}:
            notes = NOTES.read_text(encoding="utf-8").splitlines() if NOTES.exists() else []
            a.speak("Your latest notes: " + "; ".join(notes[-5:]) if notes else "You have no notes.")
        elif m := re.match(a.RUN_PATTERN, text, re.I):
            self.pending = a.spoken_to_shell(m[1]) if source == "voice" else m[1]
            print(f"About to run: {self.pending}")
            a.speak(f"Run {self.pending}? Say Julia confirm, or Julia cancel.")
            self.asked_at = time.monotonic()
        elif self.is_builtin(key):
            return super().handle(source, text)
        else:
            self.ask_model(text)
        return True

    def confirm(self, source: str, text: str) -> bool:
        key = " ".join(re.sub(r"[^a-z ]", " ", text.lower()).split())
        if source == "voice":
            approved = bool(re.fullmatch(r"(hey |ok |okay )?julia (yes|confirm)", key))
            rejected = bool(re.fullmatch(r"((hey |ok |okay )?julia )?(no|cancel)", key))
        else:
            approved = key in {"yes", "confirm"}
            rejected = not approved
        if approved:
            command, self.pending = self.pending, None
            a.run_shell_command(command)
        elif rejected:
            self.pending = None
            a.speak("Cancelled.")
        return True

    @staticmethod
    def is_builtin(key: str) -> bool:
        return bool(re.match(
            r"(run command |search (?:google )?for |google |(?:open|launch|start) (?:app )?.+|list apps$|close (?:app )?.+|quit |kill )"
            r"|(gg|g g|gee gee|jeejee|gigi|lock laptop|lock screen|close laptop|shut down laptop|shutdown laptop|turn off laptop|power off laptop|shut down|power off)$"
            r"|(open (vs ?code|visual studio code|youtube)$)"
            r"|(quit|exit|stop|goodbye|good bye|bye|help|help me|time|the time|what time is it)$"
            r"|(what's the time|what is the time|tell me the time|hello|hi|hey)$", key))


if __name__ == "__main__":
    a.Assistant = Julia
    threading.Thread(target=warm_up, daemon=True).start()
    a.main()