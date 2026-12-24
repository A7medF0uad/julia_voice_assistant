"""Blue cloud glow on the screen edges for Hyprland (GTK4 + layer-shell).

The assistant starts this once and writes "listening", "speaking" or "idle"
to its stdin. Preview it on its own with: python edge_waves.py --demo
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import textwrap
import threading
import time
from ctypes import CDLL

COLORS = ((0.22, 0.74, 0.97), (0.15, 0.39, 0.92), (0.51, 0.55, 0.97), (0.05, 0.65, 0.91))
MODES = {"listening": (0.8, 0.85, 0.55), "speaking": (1.7, 1.15, 0.75)}  # speed, size, alpha


def draw_clouds(cr, width: int, height: int, t: float, mode: str, fade: float) -> None:
    """Paint soft drifting blobs centred on the four edges. Needs only pycairo."""
    import cairo

    _, size, alpha = MODES[mode]
    base = max(60.0, min(width, height) * 0.11) * size
    edges = ((width, lambda p: (p, 0)), (height, lambda p: (width, p)),
             (width, lambda p: (width - p, height)), (height, lambda p: (0, height - p)))
    for side, (length, point) in enumerate(edges):
        count = max(4, int(length // (base * 1.3)))
        for i in range(count + 1):
            phase = i * 1.7 + side * 2.3
            position = i * length / count + 55 * math.sin(t * 0.7 + phase)
            radius = base * (1.0 + 0.3 * math.sin(t * 1.3 + phase * 1.9))
            x, y = point(position)
            r, g, b = COLORS[(i + side) % len(COLORS)]
            gradient = cairo.RadialGradient(0, 0, 0, 0, 0, radius)
            for stop, strength in ((0, 0.8), (0.35, 0.45), (0.7, 0.12), (1, 0.0)):
                gradient.add_color_stop_rgba(stop, r, g, b, strength * alpha * fade)
            cr.save()
            cr.translate(x, y)
            cr.scale(2.2, 1.0) if side in (0, 2) else cr.scale(1.0, 2.2)  # stretch along the edge
            cr.set_source(gradient)
            cr.rectangle(-radius, -radius, radius * 2, radius * 2)
            cr.fill()
            cr.restore()


def draw_caption(cr, width: int, height: int, text: str, fade: float) -> None:
    """White text in the middle of the screen, with no background box."""
    import cairo

    size = max(20.0, height * 0.028)
    lines = textwrap.wrap(" ".join(text.split()), width=max(20, int(width * 0.6 / (size * 0.55))))
    if len(lines) > 6:
        lines = lines[:6]
        lines[-1] += " …"
    if not lines:
        return
    cr.save()
    cr.select_font_face("sans-serif", cairo.FontSlant.NORMAL, cairo.FontWeight.BOLD)
    cr.set_font_size(size)
    widths = [cr.text_extents(line).x_advance for line in lines]
    step = size * 1.45
    top = (height - step * len(lines)) / 2
    cr.set_line_join(cairo.LineJoin.ROUND)
    for number, (line, line_width) in enumerate(zip(lines, widths)):
        cr.move_to((width - line_width) / 2, top + step * number + size)
        cr.text_path(line)
        # A thin dark outline keeps white letters readable over light windows.
        cr.set_source_rgba(0, 0, 0, 0.55 * fade)
        cr.set_line_width(size * 0.14)
        cr.stroke_preserve()
        cr.set_source_rgba(1, 1, 1, fade)
        cr.fill()
    cr.restore()


def run(demo: bool) -> None:
    CDLL("libgtk4-layer-shell.so")  # must load before GTK
    import cairo
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gdk, GLib, Gtk
    from gi.repository import Gtk4LayerShell as Layer

    state = {"mode": "speaking" if demo else "idle", "shown": "speaking", "fade": 0.0,
             "t": 0.0, "last": time.monotonic(),
             "text": "This is what Julia is saying." if demo else "", "hold": 0.0}
    windows: list = []
    loop = GLib.MainLoop()

    def make_window(monitor) -> None:
        window = Gtk.Window()
        Layer.init_for_window(window)
        Layer.set_namespace(window, "julia-clouds")
        Layer.set_layer(window, Layer.Layer.OVERLAY)
        Layer.set_monitor(window, monitor)
        for edge in (Layer.Edge.TOP, Layer.Edge.BOTTOM, Layer.Edge.LEFT, Layer.Edge.RIGHT):
            Layer.set_anchor(window, edge, True)
        Layer.set_exclusive_zone(window, -1)
        Layer.set_keyboard_mode(window, Layer.KeyboardMode.NONE)
        area = Gtk.DrawingArea()
        def draw(_area, cr, w, h) -> None:
            draw_clouds(cr, w, h, state["t"], state["shown"], state["fade"])
            if state["shown"] == "speaking":
                draw_caption(cr, w, h, state["text"], state["fade"])

        area.set_draw_func(draw)
        window.set_child(area)
        # An empty input region lets every click pass through to your apps.
        window.connect("map", lambda w: w.get_surface().set_input_region(cairo.Region()))
        windows.append((window, area))

    def tick() -> bool:
        now = time.monotonic()
        step, state["last"] = min(0.1, now - state["last"]), now
        holding = now < state["hold"]  # keep short replies on screen long enough to read
        active = holding or state["mode"] in MODES
        if state["mode"] in MODES:
            state["shown"] = state["mode"]
        state["fade"] = max(0.0, min(1.0, state["fade"] + step * (5 if active else -3)))
        state["t"] += step * MODES[state["shown"]][0]
        visible = state["fade"] > 0
        for window, area in windows:
            if window.get_visible() != visible:
                window.set_visible(visible)
            if visible:
                area.queue_draw()
        return True

    def read_commands() -> None:
        for line in sys.stdin:
            line = line.strip()
            if line.startswith("say:"):
                try:
                    state["text"] = json.loads(line[4:])
                except ValueError:
                    continue
                state["hold"] = time.monotonic() + min(8.0, max(1.5, len(state["text"]) * 0.05))
                state["shown"] = "speaking"
            else:
                if line == "listening":
                    state["hold"] = 0.0
                state["mode"] = line
        GLib.idle_add(loop.quit)  # assistant closed the pipe

    Gtk.init()
    if not Layer.is_supported():
        sys.exit("Layer shell isn't supported by this compositor.")
    provider = Gtk.CssProvider()
    provider.load_from_data(b"window { background: transparent; }")
    display = Gdk.Display.get_default()
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    monitors = display.get_monitors()
    for index in range(monitors.get_n_items()):
        make_window(monitors.get_item(index))
    GLib.timeout_add(40, tick)
    if demo:
        GLib.timeout_add_seconds(6, loop.quit)
    else:
        threading.Thread(target=read_commands, daemon=True).start()
    loop.run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="show the glow for 6 seconds")
    run(parser.parse_args().demo)
