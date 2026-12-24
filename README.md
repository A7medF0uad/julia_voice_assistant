# Julia Voice Assistant

<div align="center">

<img src="screenshot-2026-12-24_17-14-17.png" width="85%">

</div>

---

Julia is a local-first Python voice and keyboard assistant for Linux/Omarchy and also includes basic macOS and Windows command handling. It can control applications and the desktop, run confirmed shell commands, dictate text, manage simple notes and timers, report weather/status, and optionally answer questions through a local Ollama model.

The project has two entry points:

- `python assistant.py` starts the core assistant with microphone and keyboard input.
- `python julia.py` starts the Julia personality layer, wake-name filtering, local LLM fallback, dictation, timers, notes, weather, and additional Omarchy commands.

Use `--text` with either entry point to disable microphone input.

## What it can do

### General assistant

- Listen for voice phrases through Google Speech Recognition.
- Accept commands from the keyboard for the same command paths.
- Speak responses through Microsoft Edge neural TTS, Piper, or a local `pyttsx3` voice.
- Open applications discovered from XDG `.desktop` files and common Omarchy launchers.
- Search Google.
- Close matching application windows or exact process names.
- Lock or power off the computer after confirmation.
- Confirm shell commands before they execute.
- Convert dictated words such as `dash`, `dot`, `slash`, `underscore`, `pipe`, and `tilde` into shell syntax.
- Show desktop notifications and optional edge-glow status graphics on Wayland.

### Julia mode

- Use `Julia` as a voice wake name.
- Ask a concise question and receive a streamed answer from a local Ollama model.
- Dictate text into the currently focused application with `wtype`.
- Delete words with Ctrl+Backspace or Ctrl+W in terminals.
- Save and read notes from `~/.julia_notes.txt`.
- Copy text to the Wayland clipboard with `wl-copy`.
- Set timers.
- Check local weather from `wttr.in`.
- Report disk space, battery state, and load average.
- Refresh the desktop application index.
- Open the Omarchy menu.
- Pause microphone recording while the screen is locked.

## Example commands

The wake name is required for most Julia voice commands:

```text
Julia, open Firefox
Julia, close Music
Julia, list apps
Julia, status
Julia, weather
Julia, briefing
Julia, set a timer for 5 minutes
Julia, note buy milk
Julia, read my notes
Julia, copy hello
Julia, insert see you tomorrow
Julia, backspace three
Julia, run ls dash la
Julia, confirm
Julia, GG
Julia, close laptop
```

Keyboard mode can use the commands without a wake name. Shell and shutdown actions always require confirmation.

The core commands include:

| Command | Action |
| --- | --- |
| `open <app>` | Open a desktop app or executable |
| `close <app>` | Close a matching window or exact process |
| `search for <topic>` | Open a Google search |
| `run command <command>` | Show and confirm a shell command |
| `time` | Speak the current time |
| `GG` / `lock the screen` | Lock the computer |
| `close laptop` | Power off after keyboard confirmation |
| `help` | Display available core commands |
| `quit` | Stop Julia |

## Requirements

### Python

Python 3.10 or newer is recommended. The project has been tested manually with Python 3.15 and unit-tested on the included system.

Create an isolated environment:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

This installs:

- `SpeechRecognition` for Google speech recognition
- `PyAudio` for microphone input
- `edge-tts` for the neural voice
- `pyttsx3` for the local fallback voice

Microphone operation may require system audio and PortAudio packages.

### Optional Linux tools

On Arch Linux/Omarchy:

```bash
sudo pacman -S --needed portaudio mpv wtype wl-clipboard
```

- `mpv`, `ffplay`, `afplay`, or `aplay` is needed for spoken audio playback.
- `wtype` enables dictated text and word deletion.
- `wl-copy` enables clipboard copy.
- `hyprctl` and a Hyprland session improve window close detection and screen-lock detection.
- `notify-send` enables desktop notifications.
- `pkill` and `pgrep` are used for exact process-name fallback.
- `systemctl` or `loginctl` is used for shutdown.

## Ollama local LLM mode

Julia mode can answer general questions through Ollama:

```bash
ollama serve
ollama pull llama3.2:1b
python julia.py
```

The model is warmed in the background at startup. Configuration environment variables:

```bash
JULIA_MODEL=llama3.2:1b JULIA_CITY=Alexandria python julia.py
JULIA_SPEED=1.4 python julia.py
```

- `JULIA_MODEL` changes the Ollama model name.
- `JULIA_CITY` changes the weather location.
- `JULIA_SPEED` changes speech rate; `1.0` is normal and higher values are faster.
- `JULIA_VOICE` can select an installed Piper voice.

If Ollama is not running or the model is missing, Julia reports that the local brain is offline.

## `.env` configuration

Copy the tracked template to create local configuration:

```bash
cp .env.example .env
```

Edit `.env` as needed:

```dotenv
JULIA_CITY=Alexandria
JULIA_MODEL=llama3.2:1b
JULIA_SPEED=1.4
JULIA_VOICE=en_US-amy-medium
```

The project loads `.env` automatically on startup. Existing shell/environment
variables take precedence. `.env` is ignored by Git; `.env.example` is the only
template that should be committed. The format supports plain `KEY=VALUE` lines,
optional `export` prefixes, and simple matching single or double quotes.

## Voice recognition and privacy

Voice recognition uses Google's recognition API. Microphone audio is sent to Google to produce a phrase, including in Julia wake-name mode. Ollama answers stay local once Ollama is running.

Edge neural TTS sends text to Microsoft when that provider is selected. Piper and `pyttsx3` remain local.

Shell command and shutdown confirmations are safety gates, but confirmation does not make an arbitrary command safe. Users should inspect commands before confirmation and avoid running untrusted or destructive commands.

The assistant currently has no permission sandbox, command allowlist, or audit log.

## Piper offline voice

Piper is an optional natural local voice. The code expects a separate environment at `~/.local/share/julia-voice`.

Example setup:

```bash
mise exec python@3.13 -- python -m venv ~/.local/share/julia-voice
~/.local/share/julia-voice/bin/pip install piper-tts
~/.local/share/julia-voice/bin/python -m piper.download_voices \
  en_US-amy-medium --data-dir ~/.local/share/julia-voice
```

Voice selection order is Edge TTS, Piper, then `pyttsx3`.

## Edge-glow overlay

The optional overlay is GTK4 and requires Omarchy/Hyprland plus system GTK bindings:

```bash
sudo pacman -S --needed gtk4 gtk4-layer-shell python-gobject python-cairo
/usr/bin/python3 edge_waves.py --demo
```

If the assistant uses an isolated virtual environment, GTK bindings are normally unavailable there. Use system-site-packages or run the overlay through `/usr/bin/python3`:

```bash
python -m venv --system-site-packages .venv
```

The assistant starts the overlay only in a Linux Wayland session. It is not supported on macOS or Windows.

## Running and testing

```bash
python assistant.py --text
python julia.py --text
python -m unittest -v
```

The unit tests mock audio and desktop side effects. They verify command routing and focused functions, but do not exercise real speech recognition, Ollama, app launching, window closing, or system shutdown.

## Known limitations

- Google Speech Recognition is the only built-in microphone recognition backend; wake-word detection is not a local always-listening wake-word model.
- Speech recognition requires an internet connection and privacy-sensitive audio is sent to Google.
- No Ollama model is bundled. General questions require Ollama and a downloaded model.
- App discovery depends on XDG desktop entries and may not find every Flatpak or web app.
- Closing apps is conservative: it avoids loose process matching and SIGKILL, but some apps may need manual closure or an app-specific window class.
- The name filter cannot correct every speech-recognition transcription.
- macOS and Windows have less complete app-control and lock behavior than Omarchy/Linux.
- Shell commands run with the user's OS permissions and are not sandboxed.
- The local brain has no tool-calling or computer-control protocol beyond Julia's built-in command handlers.
- Notes are stored in plain text.
- Weather depends on `wttr.in`.
- Timers are in-memory and are lost when the process exits.
- The edge overlay relies on GTK4, gtk4-layer-shell, Hyprland/Wayland, and system Python bindings.
- No installer, systemd/desktop autostart entry, or packaged release is included.
- No CI workflow or automatic lint/type-check configuration is included.
- The shutdown command is user-confirmed but can still power off the machine if confirmation is misinterpreted or granted accidentally.

## Current project structure

```text
assistant.py       Core assistant, audio, app discovery/control, command routing
julia.py           Julia wake-name and local Ollama extension
edge_waves.py      Optional GTK4/Wayland overlay
test_assistant.py  Core unit tests
test_julia.py      Julia routing and behavior unit tests
requirements.txt   Python runtime dependencies
```
