"""Hand-drawn controls for the MusicMatch window.

Tk's canvas doesn't anti-alias, so every control is painted with Pillow at SS× size
and downsampled, then shown as an image. Sizes passed in are device pixels (already
multiplied by the window's scale factor `s`)."""

from __future__ import annotations

import functools
import sys
import tkinter as tk
import tkinter.font as tkfont
from collections.abc import Callable

from PIL import Image, ImageDraw, ImageOps, ImageTk

from .logo import _mask as logo_mask

SS = 4

BG = "#1a1a1a"
CONTROL = "#262626"
CONTROL_HI = "#3d3d3d"
HAIRLINE = "#2e2e2e"
TEXT = "#ededed"
TEXT_2 = "#a6a6a6"
TEXT_3 = "#8c8c8c"
ERROR = "#f08a75"
STAGE_IDLE = "#2b2b2b"

RGBf = tuple[float, float, float]


class ThemedScrollbar(tk.Canvas):
    def __init__(self, parent, orient, command):
        super().__init__(parent, width=12, height=12, bg=BG,
                         highlightthickness=0, bd=0, takefocus=True)
        self.vertical = orient == "vertical"
        self.command = command
        self.first, self.last = 0.0, 1.0
        self._drag = None
        self._hover = False
        self.bind("<Configure>", self._draw)
        self.bind("<Enter>", lambda _event: self._highlight(True))
        self.bind("<Leave>", lambda _event: self._highlight(False))
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        for key, amount in (("<Up>", -1), ("<Down>", 1), ("<Left>", -1), ("<Right>", 1)):
            self.bind(key, lambda _event, amount=amount: self.command("scroll", amount, "units"))
        for key, amount in (("<Prior>", -1), ("<Next>", 1)):
            self.bind(key, lambda _event, amount=amount: self.command("scroll", amount, "pages"))
        self.bind("<Home>", lambda _event: self.command("moveto", 0))
        self.bind("<End>", lambda _event: self.command("moveto", 1))

    def set(self, first, last):
        self.first, self.last = float(first), float(last)
        self._draw()

    def _geometry(self):
        length = self.winfo_height() if self.vertical else self.winfo_width()
        length = max(1, length - 4)
        thumb = min(length, max(24, length * (self.last - self.first)))
        travel = length - thumb
        span = 1 - (self.last - self.first)
        start = 2 + (travel * self.first / span if span > 0 else 0)
        return start, thumb, travel, span

    def _draw(self, _event=None):
        self.delete("thumb")
        if self.last - self.first >= 1:
            return
        start, thumb, _travel, _span = self._geometry()
        color = TEXT_3 if self._hover or self._drag is not None else CONTROL_HI
        coords = (6, start + 3, 6, start + thumb - 3) if self.vertical else (start + 3, 6, start + thumb - 3, 6)
        self.create_line(*coords, fill=color, width=6, capstyle="round", tags="thumb")

    def _highlight(self, active):
        self._hover = active
        self._draw()

    def _press(self, event):
        self.focus_set()
        if self.last - self.first >= 1:
            return
        position = event.y if self.vertical else event.x
        start, thumb, _travel, _span = self._geometry()
        if start <= position <= start + thumb:
            self._drag = (position, self.first)
        else:
            self.command("scroll", -1 if position < start else 1, "pages")
        self._draw()

    def _motion(self, event):
        if self._drag is None:
            return
        position = event.y if self.vertical else event.x
        origin, first = self._drag
        _start, _thumb, travel, span = self._geometry()
        if travel > 0:
            self.command("moveto", max(0, min(span, first + (position - origin) * span / travel)))

    def _release(self, _event):
        self._drag = None
        self._draw()


class ScrollableFrame(tk.Frame):
    def __init__(self, parent, center_content=True):
        super().__init__(parent, bg=BG)
        self.center_content = center_content
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0,
                                xscrollincrement=20, yscrollincrement=20, takefocus=True)
        vertical = ThemedScrollbar(self, orient="vertical", command=self.canvas.yview)
        horizontal = ThemedScrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.content = tk.Frame(self.canvas, bg=BG)
        self._window = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self._wheel_remainder = {"x": 0.0, "y": 0.0}
        self._sync_job = None
        self.winfo_toplevel().bind("<Configure>", self._content_changed, add="+")
        self.canvas.bind("<Configure>", self._sync_content)
        self.winfo_toplevel().bind("<MouseWheel>", self._mousewheel, add="+")
        if sys.platform not in ("win32", "darwin"):
            self.winfo_toplevel().bind("<Button-4>", self._mousewheel, add="+")
            self.winfo_toplevel().bind("<Button-5>", self._mousewheel, add="+")
        for key, amount in (("<Prior>", -1), ("<Next>", 1)):
            self.canvas.bind(key, lambda _event, amount=amount: self.canvas.yview_scroll(amount, "pages"))

    def fit_content(self, max_width: int, max_height: int) -> None:
        self.update_idletasks()
        self.canvas.configure(width=min(self.content.winfo_reqwidth(), max_width),
                              height=min(self.content.winfo_reqheight(), max_height))

    def _sync_content(self, _event=None) -> None:
        self._sync_job = None
        content_width = self.content.winfo_reqwidth()
        width = max(content_width, self.canvas.winfo_width())
        height = max(self.content.winfo_reqheight(), self.canvas.winfo_height())
        offset = (width - content_width) // 2 if getattr(self, "center_content", True) else 0
        self.canvas.coords(self._window, offset, 0)
        self.canvas.configure(scrollregion=(0, 0, width, height))

    def _content_changed(self, event) -> None:
        widget = event.widget
        while widget is not None and widget is not self.content:
            widget = getattr(widget, "master", None)
        if widget is not None and self._sync_job is None:
            self._sync_job = self.after_idle(self._sync_content)

    def _mousewheel(self, event):
        widget = event.widget
        while widget is not None and widget is not self:
            widget = getattr(widget, "master", None)
        if widget is None:
            return
        axis = "x" if event.state & 0x1 else "y"
        view = self.canvas.xview if axis == "x" else self.canvas.yview
        if view() == (0.0, 1.0):
            return
        button = getattr(event, "num", None)
        if button in (4, 5):
            movement = -3 if button == 4 else 3
        else:
            movement = -event.delta if sys.platform == "darwin" else -event.delta / 120 * 3
        self._wheel_remainder[axis] += movement
        units = int(self._wheel_remainder[axis])
        self._wheel_remainder[axis] -= units
        scroll = self.canvas.xview_scroll if axis == "x" else self.canvas.yview_scroll
        if units:
            scroll(units, "units")
        return "break"


def to_rgb(color: str) -> RGBf:
    color = color.lstrip("#")
    return tuple(int(color[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def to_hex(color) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, round(c))) for c in color[:3]))


def mix(a, b, t: float) -> RGBf:
    a = to_rgb(a) if isinstance(a, str) else a
    b = to_rgb(b) if isinstance(b, str) else b
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))  # type: ignore[return-value]


def _channel(value: float) -> float:
    value = max(0.0, min(255.0, float(value))) / 255
    return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4


def luminance(color) -> float:
    r, g, b = (to_rgb(color) if isinstance(color, str) else tuple(color)[:3])
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(a, b) -> float:
    la, lb = luminance(a), luminance(b)
    high, low = max(la, lb), min(la, lb)
    return (high + 0.05) / (low + 0.05)


def ink_for(bg) -> str:
    return "#111111" if contrast("#111111", bg) >= contrast("#ffffff", bg) else "#ffffff"


def stage_color(light_rgb, brightness: int) -> str:
    if light_rgb is None:
        return STAGE_IDLE
    r, g, b = (float(v) for v in tuple(light_rgb)[:3])
    top = max(r, g, b)
    if top < 8:
        return STAGE_IDLE
    scale = 255.0 / top
    r, g, b = r * scale, g * scale, b * scale
    grey = (r + g + b) / 3
    r, g, b = (v + (grey - v) * 0.10 for v in (r, g, b))
    level = 0.30 + 0.62 * max(0.0, min(100.0, float(brightness))) / 100
    return to_hex((r * level, g * level, b * level))


def fit_text(text: str, font, max_w: float) -> str:
    if not text:
        return ""
    if font.measure(text) <= max_w:
        return text
    trimmed = text
    while trimmed and font.measure(trimmed.rstrip() + "…") > max_w:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + "…") if trimmed.strip() else "…"


def wrap_text(text: str, font, max_w: float, max_lines: int = 2) -> list[str]:
    if not text:
        return []
    if max_lines <= 1:
        return [fit_text(text, font, max_w)]
    if font.measure(text) <= max_w:
        return [text]
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if not current or font.measure(trial) <= max_w:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines - 1] + [" ".join(lines[max_lines - 1:])]
    return [fit_text(line, font, max_w) for line in lines[:max_lines]]


def font_family(root: tk.Misc) -> str:
    available = set(tkfont.families(root))
    if sys.platform == "darwin":
        prefs = ("SF Pro Text", "SF Pro", "Helvetica Neue")
    else:
        prefs = ("Segoe UI Variable Text", "Segoe UI", "Helvetica", "Arial")
    return next((f for f in prefs if f in available), "TkDefaultFont")


def scale_factor(root: tk.Misc) -> float:
    # macOS already works in points (Retina is handled by the OS).
    if sys.platform == "darwin":
        return 1.0
    return max(1.0, root.winfo_fpixels("1i") / 96)


class Painter:
    """Supersampled RGBA drawing surface."""

    def __init__(self, w: float, h: float):
        self.w, self.h = max(1, round(w)), max(1, round(h))
        self.img = Image.new("RGBA", (self.w * SS, self.h * SS), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.img)

    def rrect(self, x0, y0, x1, y1, r, fill, outline=None, width=1.0):
        self.d.rounded_rectangle(
            (x0 * SS, y0 * SS, x1 * SS - 1, y1 * SS - 1),
            radius=r * SS,
            fill=fill,
            outline=outline,
            width=max(1, round(width * SS)) if outline else 0,
        )

    def circle(self, cx, cy, r, fill, outline=None, width=1.0):
        self.d.ellipse(
            ((cx - r) * SS, (cy - r) * SS, (cx + r) * SS, (cy + r) * SS),
            fill=fill,
            outline=outline,
            width=max(1, round(width * SS)) if outline else 0,
        )

    def line(self, x0, y0, x1, y1, fill, width=1.0):
        self.d.line((x0 * SS, y0 * SS, x1 * SS, y1 * SS), fill=fill, width=max(1, round(width * SS)))

    def image(self) -> Image.Image:
        return self.img.resize((self.w, self.h), Image.LANCZOS)

    def photo(self) -> ImageTk.PhotoImage:
        return ImageTk.PhotoImage(self.image())


@functools.lru_cache(maxsize=64)
def _panel_corners(radius: int, fill) -> tuple[Image.Image, ...]:
    painter = Painter(radius * 2, radius * 2)
    painter.rrect(0, 0, radius * 2, radius * 2, radius, fill=fill)
    image = painter.image()
    return tuple(image.crop(box) for box in ((0, 0, radius, radius),
                 (radius, 0, radius * 2, radius), (0, radius, radius, radius * 2),
                 (radius, radius, radius * 2, radius * 2)))


def rounded_panel(width: int, height: int, radius: float, fill) -> Image.Image:
    """Fill at display resolution, reusing small antialiased corners."""
    radius = max(1, min(round(radius), width // 2, height // 2))
    image = Image.new("RGBA", (width, height), fill)
    for corner, position in zip(_panel_corners(radius, fill),
                                ((0, 0), (width - radius, 0), (0, height - radius),
                                 (width - radius, height - radius))):
        image.paste(corner, position)
    return image


def _outline_panel(width: int, height: int, radius: float, fg: str, bg: str, thickness: int) -> Image.Image:
    outer = rounded_panel(width, height, radius, fg)
    inner = rounded_panel(max(1, width - 2 * thickness), max(1, height - 2 * thickness),
                          max(1, radius - thickness), bg)
    outer.alpha_composite(inner, (thickness, thickness))
    return outer


@functools.lru_cache(maxsize=64)
def _slider_knob(height: int, radius: float, color: str) -> Image.Image:
    painter = Painter(height, height)
    painter.circle(height / 2, height / 2, radius, fill=color)
    return painter.image()


class Control(tk.Canvas):
    def __init__(self, parent: tk.Misc, s: float, w: float, h: float,
                 fg: str = TEXT, bg: str = BG):
        super().__init__(parent, width=round(w), height=round(h), bg=bg,
                         highlightthickness=0, bd=0, takefocus=True, cursor="hand2")
        self.s = s
        self.w, self.h = round(w), round(h)
        self.fg, self.bg = fg, bg
        self.pad = 3 * s
        self.focused = False
        self.enabled = True
        self._mouse = False
        self._ring = False
        self._var_trace = None
        self._photo: ImageTk.PhotoImage | None = None
        self._img_id = self.create_image(0, 0, anchor="nw")
        self.bind("<FocusIn>", self._focus_in, add="+")
        self.bind("<FocusOut>", self._focus_out, add="+")
        self.bind("<Button-1>", self._mouse_press, add="+")
        self.bind("<KeyPress>", self._any_key, add="+")

    def _fg_color(self) -> str:
        return to_hex(mix(self.fg, self.bg, 0.65)) if not self.enabled else self.fg

    def _focus_in(self, _event=None) -> None:
        self.focused = True
        self._ring = not self._mouse
        self.draw()

    def _focus_out(self, _event=None) -> None:
        self.focused = False
        self._ring = False
        self._mouse = False
        self.draw()

    def _mouse_press(self, _event=None) -> None:
        if not self.enabled:
            return
        self._mouse = True
        self._ring = False
        self.focus_set()
        self.draw()

    def _watch(self, var, callback) -> None:
        self._var_trace = (var, var.trace_add("write", lambda *_: callback()))
        self.bind("<Destroy>", self._destroyed, add="+")

    def _destroyed(self, _event=None) -> None:
        item = self._var_trace
        if item is not None:
            self._var_trace = None
            var, trace_id = item
            try:
                var.trace_remove("write", trace_id)
            except (tk.TclError, ValueError):
                pass

    def _any_key(self, _event=None) -> None:
        if not self.enabled:
            return
        self._keyboard()

    def _keyboard(self) -> None:
        self._mouse = False
        if self.focused and not self._ring:
            self._ring = True
            self.draw()

    def set_colors(self, fg: str, bg: str) -> None:
        self.fg, self.bg = fg, bg
        self.configure(bg=bg)
        self.draw()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self.configure(takefocus=1 if self.enabled else 0,
                       cursor="hand2" if self.enabled else "")
        if not self.enabled:
            self._ring = False
        self.draw()

    def _draw_ring(self, painter: Painter, radius: float) -> None:
        if self._ring and self.enabled:
            painter.rrect(0, 0, self.w, self.h, radius, fill=None,
                          outline=self._fg_color(), width=1.5 * self.s)

    def show(self, painter: Painter) -> None:
        self._photo = painter.photo()
        self.itemconfig(self._img_id, image=self._photo)

    def draw(self) -> None:
        pass


class Toggle(Control):
    def __init__(self, parent, s: float, var: tk.BooleanVar, command=None, fg: str = TEXT, bg: str = BG):
        super().__init__(parent, s, 36 * s + 6 * s, 20 * s + 6 * s, fg, bg)
        self.var, self.command = var, command
        self.pos = 1.0 if var.get() else 0.0
        self._anim_token = 0
        self.bind("<Button-1>", self._click, add="+")
        self.bind("<space>", self._key_toggle, add="+")
        self.bind("<Return>", self._key_toggle, add="+")
        self._watch(var, self._sync)
        self.draw()

    def _activate(self) -> None:
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _click(self, _event=None) -> None:
        if self.enabled:
            self._activate()

    def _key_toggle(self, _event=None):
        if not self.enabled:
            return "break"
        self._keyboard()
        self._activate()
        return "break"

    def _sync(self) -> None:
        target = 1.0 if self.var.get() else 0.0
        if target != self.pos:
            self._anim_token += 1
            token = self._anim_token
            _animate(self, self.pos, target, lambda pos: self._set_pos(pos, token))

    def _set_pos(self, pos: float, token: int | None = None) -> None:
        if token is not None and token != self._anim_token:
            return
        self.pos = pos
        self.draw()

    def draw(self) -> None:
        s, p = self.s, Painter(self.w, self.h)
        fg = self._fg_color()
        x0 = y0 = self.pad
        x1, y1 = self.w - self.pad, self.h - self.pad
        shape_h = y1 - y0
        radius = shape_h / 2
        if self.pos > 0.001:
            p.rrect(x0, y0, x1, y1, radius, fill=to_hex(mix(self.bg, fg, self.pos)))
        if self.pos < 0.999:
            outline = to_hex(mix(self.bg, fg, 0.55 * (1 - self.pos)))
            p.rrect(x0, y0, x1, y1, radius, fill=None, outline=outline, width=1.5 * s)
        r = (6 + self.pos) * s
        cx = x0 + shape_h / 2 + (x1 - x0 - shape_h) * self.pos
        cy = (y0 + y1) / 2
        knob = to_hex(mix(mix(self.bg, fg, 0.7), self.bg, self.pos))
        p.circle(cx, cy, r, fill=knob)
        self._draw_ring(p, radius + self.pad)
        self.show(p)


class Slider(Control):
    def __init__(self, parent, s: float, width: float, var: tk.Variable, lo: float, hi: float,
                 step: float, on_change=None, on_release=None, fg: str = TEXT, bg: str = BG):
        super().__init__(parent, s, width, 24 * s + 6 * s, fg, bg)
        self.var, self.lo, self.hi, self.step = var, lo, hi, step
        self.on_change, self.on_release = on_change, on_release
        self.knob_r = 7 * self.s
        self._key_release_job = None
        self.bind("<Button-1>", self._drag, add="+")
        self.bind("<B1-Motion>", self._drag, add="+")
        self.bind("<ButtonRelease-1>", self._release_mouse, add="+")
        self.bind("<Configure>", self._on_configure, add="+")
        for key, direction in (("<Left>", -1), ("<Down>", -1), ("<Right>", 1), ("<Up>", 1)):
            self.bind(key, lambda event, direction=direction: self._nudge(direction, event), add="+")
        self.bind("<Home>", lambda event: self._jump(self.lo), add="+")
        self.bind("<End>", lambda event: self._jump(self.hi), add="+")
        self._watch(var, self.draw)
        self.draw()

    def _on_configure(self, event) -> None:
        if event.width != self.w:
            self.w = event.width
            self.draw()

    def _value(self) -> float:
        try:
            return float(self.var.get())
        except (tk.TclError, ValueError):
            return float(self.lo)

    def _set_from_pointer(self, event) -> None:
        pad = self.knob_r + self.pad
        span = max(1.0, self.w - 2 * pad)
        frac = min(1.0, max(0.0, (event.x - pad) / span))
        value = round((self.lo + frac * (self.hi - self.lo)) / self.step) * self.step
        value = max(self.lo, min(self.hi, value))
        value = int(round(value)) if isinstance(self.var, tk.IntVar) else round(value, 3)
        if value != self.var.get():
            self.var.set(value)
            if self.on_change:
                self.on_change(value)

    def _drag(self, event) -> None:
        if self.enabled:
            self._set_from_pointer(event)

    def _release_mouse(self, _event=None) -> None:
        self._cancel_key_release()
        self._fire_release()

    def _fire_release(self) -> None:
        if self.on_release:
            self.on_release()

    def _cancel_key_release(self) -> None:
        if self._key_release_job is not None:
            self.after_cancel(self._key_release_job)
            self._key_release_job = None

    def _key_released(self) -> None:
        self._key_release_job = None
        self._fire_release()

    def _set_key_value(self, target: float) -> None:
        target = max(self.lo, min(self.hi, target))
        if isinstance(self.var, tk.IntVar):
            value = int(round(target))
        else:
            value = round(target, 3)
        if value == self.var.get():
            return
        self.var.set(value)
        if self.on_change:
            self.on_change(value)
        self._cancel_key_release()
        self._key_release_job = self.after(400, self._key_released)

    def _nudge(self, direction: int, event):
        if not self.enabled:
            return "break"
        self._keyboard()
        step = self.step
        if (self.hi - self.lo) / self.step > 20 and getattr(event, "state", 0) & 0x1:
            step *= 5
        self._set_key_value(self._value() + direction * step)
        return "break"

    def _jump(self, target: float):
        if not self.enabled:
            return "break"
        self._keyboard()
        self._set_key_value(target)
        return "break"

    def draw(self) -> None:
        value = self._value()
        frac = (min(self.hi, max(self.lo, value)) - self.lo) / (self.hi - self.lo)
        s, fg, bg = self.s, self._fg_color(), self.bg
        pad, cy, th = self.pad + self.knob_r, self.h / 2, 3 * s
        x = pad + frac * max(0, self.w - 2 * pad)
        image = Image.new("RGBA", (max(1, self.w), max(1, self.h)))
        if self._ring and self.enabled:
            thickness = max(1, round(1.5 * s))
            image.alpha_composite(_outline_panel(max(1, self.w), max(1, self.h), self.h / 2,
                                                 fg, bg, thickness))
        track_width = max(1, round(self.w - 2 * pad + th))
        track_height = max(1, round(th))
        position = (round(pad - th / 2), round(cy - th / 2))
        image.alpha_composite(rounded_panel(track_width, track_height, th / 2,
                                            to_hex(mix(bg, fg, 0.28))), position)
        active_width = min(track_width, max(1, round(x - pad + th)))
        image.alpha_composite(rounded_panel(active_width, track_height, th / 2, fg), position)
        image.alpha_composite(_slider_knob(self.h, self.knob_r, fg), (round(x - self.h / 2), 0))
        self._photo = ImageTk.PhotoImage(image)
        self.itemconfig(self._img_id, image=self._photo)


class Segmented(Control):
    def __init__(self, parent, s: float, options: list[tuple[str, str]], var: tk.StringVar,
                 font, command=None, fg: str = TEXT, bg: str = BG, pad: float = 10):
        self._font_obj = tkfont.Font(font=font)
        self.widths = [self._font_obj.measure(label) + 2 * pad * s for label, _ in options]
        content_w = sum(self.widths) + 4 * s
        super().__init__(parent, s, content_w + 6 * s, 28 * s + 6 * s, fg, bg)
        self.options, self.var, self.command = options, var, command
        self.values = [v for _, v in options]
        self.pos_left, self.pos_width = self._target(self._index())
        self.texts = []
        x = self.pad + 2 * s
        for (label, _), seg_width in zip(options, self.widths):
            self.texts.append(self.create_text(x + seg_width / 2, self.h / 2, text=label, font=font))
            x += seg_width
        self._anim_token = 0
        self.bind("<Button-1>", self._click, add="+")
        self.bind("<Left>", lambda event: self._key_step(-1), add="+")
        self.bind("<Right>", lambda event: self._key_step(1), add="+")
        self._watch(var, self._sync)
        self.draw()

    def _index(self) -> int:
        return self.values.index(self.var.get()) if self.var.get() in self.values else 0

    def _target(self, index: int) -> tuple[float, float]:
        left = self.pad + 2 * self.s + sum(self.widths[:index])
        return left, self.widths[index]

    def _click(self, event) -> None:
        if not self.enabled:
            return
        x = event.x - (self.pad + 2 * self.s)
        if x < 0:
            index = 0
        else:
            index = len(self.values) - 1
            for i, seg_width in enumerate(self.widths):
                if x < seg_width:
                    index = i
                    break
                x -= seg_width
        self._select(index)

    def _select(self, index: int) -> None:
        if self.values[index] != self.var.get():
            self.var.set(self.values[index])
            if self.command:
                self.command()

    def _key_step(self, direction: int):
        if not self.enabled:
            return "break"
        self._keyboard()
        index = max(0, min(len(self.values) - 1, self._index() + direction))
        self._select(index)
        return "break"

    def _sync(self) -> None:
        target_left, target_width = self._target(self._index())
        start_left, start_width = self.pos_left, self.pos_width
        if (start_left, start_width) == (target_left, target_width):
            return
        self._anim_token += 1
        token = self._anim_token

        def apply(t: float) -> None:
            if token != self._anim_token:
                return
            self.pos_left = start_left + (target_left - start_left) * t
            self.pos_width = start_width + (target_width - start_width) * t
            self.draw()

        _animate(self, 0.0, 1.0, apply, frames=7, delay=14)

    def draw(self) -> None:
        s, fg, p = self.s, self._fg_color(), Painter(self.w, self.h)
        x0 = y0 = self.pad
        x1, y1 = self.w - self.pad, self.h - self.pad
        p.rrect(x0, y0, x1, y1, 5 * s, fill=None, outline=to_hex(mix(self.bg, fg, 0.30)), width=1 * s)
        p.rrect(self.pos_left, y0 + 2 * s, self.pos_left + self.pos_width, y1 - 2 * s, 4 * s,
                fill=to_hex(mix(self.bg, fg, 0.18)))
        self._draw_ring(p, 5 * s + self.pad)
        self.show(p)
        selected = self._index()
        other = to_hex(mix(self.bg, fg, 0.66))
        for i, item in enumerate(self.texts):
            self.itemconfig(item, fill=fg if i == selected else other)


class ColorWell(Control):
    def __init__(self, parent, s: float, color, command=None, fg: str = TEXT, bg: str = BG):
        super().__init__(parent, s, 40 * s + 6 * s, 22 * s + 6 * s, fg, bg)
        self.color, self.command = color, command
        self.bind("<Button-1>", self._click, add="+")
        self.bind("<Return>", self._key, add="+")
        self.bind("<space>", self._key, add="+")
        self.draw()

    def _click(self, _event=None) -> None:
        if self.enabled and self.command:
            self.command()

    def _key(self, _event=None):
        if not self.enabled:
            return "break"
        self._keyboard()
        if self.command:
            self.command()
        return "break"

    def set_color(self, color) -> None:
        self.color = color
        self.draw()

    def draw(self) -> None:
        s, fg, p = self.s, self._fg_color(), Painter(self.w, self.h)
        x0 = y0 = self.pad
        x1, y1 = self.w - self.pad, self.h - self.pad
        fill = to_hex(self.color) if self.enabled else to_hex(mix(self.color, self.bg, 0.65))
        p.rrect(x0, y0, x1, y1, 4 * s, fill=fill,
                outline=to_hex(mix(self.bg, fg, 0.35)), width=1 * s)
        self._draw_ring(p, 4 * s + self.pad)
        self.show(p)


class Button(Control):
    def __init__(self, parent, s: float, text: str, font, command, bg: str = BG,
                 primary: bool = False, fg: str = TEXT):
        self.font = font
        content_w = tkfont.Font(font=font).measure(text) + 24 * s
        super().__init__(parent, s, content_w + 6 * s, 28 * s + 6 * s, fg, bg)
        self.command, self.primary = command, primary
        self.hover = self.pressed = False
        self.text_id = self.create_text(self.w / 2, self.h / 2, text=text, font=font)
        self.bind("<Enter>", lambda _event: self._state(hover=True), add="+")
        self.bind("<Leave>", lambda _event: self._state(hover=False, pressed=False), add="+")
        self.bind("<Button-1>", lambda _event: self._state(pressed=True), add="+")
        self.bind("<ButtonRelease-1>", self._release, add="+")
        self.bind("<Return>", self._key_press, add="+")
        self.bind("<space>", self._key_press, add="+")
        self.draw()

    def _state(self, **changes) -> None:
        if not self.enabled:
            return
        for key, value in changes.items():
            setattr(self, key, value)
        self.draw()

    def _release(self, _event=None) -> None:
        fire = self.pressed and self.hover and self.enabled
        self.pressed = False
        self.draw()
        if fire:
            self.command()

    def _key_press(self, _event=None):
        if not self.enabled:
            return "break"
        self._keyboard()
        self.command()
        return "break"

    def set_text(self, text: str) -> None:
        content_w = tkfont.Font(font=self.font).measure(text) + 24 * self.s
        self.w = round(content_w + 6 * self.s)
        self.configure(width=self.w)
        self.itemconfig(self.text_id, text=text)
        self.coords(self.text_id, self.w / 2, self.h / 2)
        self.draw()

    def draw(self) -> None:
        s, fg, p = self.s, self._fg_color(), Painter(self.w, self.h)
        x0 = y0 = self.pad
        x1, y1 = self.w - self.pad, self.h - self.pad
        if self.primary:
            base = mix(fg, self.bg, 0.18 if self.pressed else 0.12) if (self.hover or self.pressed) else to_rgb(fg)
            p.rrect(x0, y0, x1, y1, 5 * s, fill=to_hex(base))
            text_color = self.bg
        else:
            fill = None
            if self.pressed:
                fill = to_hex(mix(self.bg, fg, 0.18))
            elif self.hover:
                fill = to_hex(mix(self.bg, fg, 0.10))
            p.rrect(x0, y0, x1, y1, 5 * s, fill=fill,
                    outline=to_hex(mix(self.bg, fg, 0.30)), width=1 * s)
            text_color = fg
        self._draw_ring(p, 5 * s + self.pad)
        self.show(p)
        self.itemconfig(self.text_id, fill=text_color)


class Stepper(Control):
    def __init__(self, parent, s: float, var: tk.IntVar, values: list[int],
                 fmt: Callable[[int], str], font, command=None, fg: str = TEXT, bg: str = BG):
        super().__init__(parent, s, 116 * s + 6 * s, 28 * s + 6 * s, fg, bg)
        self.var, self.values, self.fmt, self.command = var, values, fmt, command
        self.hover = None
        self.label = self.create_text(self.w / 2, self.h / 2, font=font)
        self.bind("<Button-1>", self._click, add="+")
        self.bind("<Motion>", self._motion, add="+")
        self.bind("<Leave>", self._leave, add="+")
        self.bind("<Left>", lambda event: self._key_step(-1), add="+")
        self.bind("<Right>", lambda event: self._key_step(1), add="+")
        self._watch(var, self.draw)
        self.draw()

    def _index(self) -> int:
        try:
            current = int(self.var.get())
        except (tk.TclError, ValueError):
            current = self.values[0]
        return min(range(len(self.values)), key=lambda i: abs(self.values[i] - current))

    def _zone(self, x: float) -> int:
        third = (self.w - 2 * self.pad) / 3
        return min(2, max(0, int((x - self.pad) // third)))

    def _step(self, index: int) -> None:
        index = max(0, min(len(self.values) - 1, index))
        if self.values[index] != self.var.get():
            self.var.set(self.values[index])
            if self.command:
                self.command()

    def _click(self, event) -> None:
        if not self.enabled:
            return
        zone = self._zone(event.x)
        if zone == 0:
            self._step(self._index() - 1)
        elif zone == 2:
            self._step(self._index() + 1)

    def _key_step(self, direction: int):
        if not self.enabled:
            return "break"
        self._keyboard()
        self._step(self._index() + direction)
        return "break"

    def _motion(self, event) -> None:
        if not self.enabled:
            zone = None
        else:
            zone = self._zone(event.x)
            if zone == 1:
                zone = None
        if zone != self.hover:
            self.hover = zone
            self.draw()

    def _leave(self, _event=None) -> None:
        if self.hover is not None:
            self.hover = None
            self.draw()

    def draw(self) -> None:
        s, fg, p = self.s, self._fg_color(), Painter(self.w, self.h)
        x0 = y0 = self.pad
        x1, y1 = self.w - self.pad, self.h - self.pad
        third = (x1 - x0) / 3
        if self.hover in (0, 2) and self.enabled:
            if self.hover == 0:
                hx0, hx1 = x0 + 2 * s, x0 + third
            else:
                hx0, hx1 = x1 - third, x1 - 2 * s
            p.rrect(hx0, y0 + 2 * s, hx1, y1 - 2 * s, 4 * s, fill=to_hex(mix(self.bg, fg, 0.10)))
        p.rrect(x0, y0, x1, y1, 5 * s, fill=None, outline=to_hex(mix(self.bg, fg, 0.30)), width=1 * s)
        index = self._index()
        cy = (y0 + y1) / 2
        minus_color = to_hex(mix(self.bg, fg, 0.35)) if index == 0 else fg
        plus_color = to_hex(mix(self.bg, fg, 0.35)) if index == len(self.values) - 1 else fg
        minus_x = x0 + third / 2
        plus_x = x1 - third / 2
        p.line(minus_x - 5 * s, cy, minus_x + 5 * s, cy, fill=minus_color, width=1.5 * s)
        p.line(plus_x - 5 * s, cy, plus_x + 5 * s, cy, fill=plus_color, width=1.5 * s)
        p.line(plus_x, cy - 5 * s, plus_x, cy + 5 * s, fill=plus_color, width=1.5 * s)
        self._draw_ring(p, 5 * s + self.pad)
        self.show(p)
        self.itemconfig(self.label, text=self.fmt(self.values[index]), fill=fg)


class TextLink(tk.Label):
    def __init__(self, parent, text: str, command, font, fg: str = TEXT, bg: str = BG):
        self._font_obj = tkfont.Font(font=font)
        self._font_obj.configure(underline=True)
        super().__init__(parent, text=text, font=self._font_obj, fg=fg, bg=bg,
                         cursor="hand2", takefocus=True, highlightthickness=0, bd=0)
        self.command = command
        self.bind("<Button-1>", self._activate)
        self.bind("<Return>", self._activate)
        self.bind("<space>", self._activate)

    def _activate(self, _event=None):
        if self.command:
            self.command()
        return "break"


def _animate(widget: tk.Misc, start: float, end: float, apply: Callable[[float], None],
             frames: int = 7, delay: int = 14) -> None:
    def step(i: int) -> None:
        t = 1 - (1 - i / frames) ** 3
        apply(start + (end - start) * t)
        if i < frames:
            widget.after(delay, step, i + 1)

    step(1)


class Stage(tk.Canvas):
    """The left panel: a flat wash of the colour the lights are showing."""

    def __init__(self, parent, s: float, fonts: dict, brightness_var: tk.IntVar,
                 sync_var: tk.BooleanVar, on_brightness, on_sync):
        self.s = s
        self.fonts = fonts
        self._font_objs = {name: tkfont.Font(font=fonts[name]) for name in ("title", "body", "small")}
        self.brightness_var = brightness_var
        self.sync_var = sync_var
        self.on_brightness = on_brightness
        self.on_sync = on_sync
        self.W, self.H = round(360 * s), round(640 * s)
        super().__init__(parent, width=self.W, height=self.H, bg=STAGE_IDLE, highlightthickness=0, bd=0)
        self._compact = False
        self._laid_out = False
        self._title = ""
        self._subtitle = ""
        self._device = ""
        self._cover: Image.Image | None = None
        self._sync_text = "Sync lights with Spotify"
        self._light = None
        self._bg_hex = STAGE_IDLE
        self._target_bg = STAGE_IDLE
        self._ink = ink_for(STAGE_IDLE)
        self._fade_token = 0
        self._cover_rect = (0, 0, 0)
        self._cover_photo: ImageTk.PhotoImage | None = None
        self._cover_key = None
        self._placeholder_key = None
        self._cover_id = self.create_image(0, 0, anchor="nw")
        ink = self._ink
        self._title_id = self.create_text(0, 0, anchor="nw", justify="left", font=fonts["title"], fill=ink)
        self._subtitle_id = self.create_text(0, 0, anchor="nw", justify="left", font=fonts["body"], fill=ink)
        self._device_id = self.create_text(0, 0, anchor="nw", justify="left", font=fonts["small"], fill=ink)
        self._bright_label_id = self.create_text(0, 0, anchor="w", text="Brightness", font=fonts["body"], fill=ink)
        self._value_id = self.create_text(0, 0, anchor="e", font=fonts["body"], fill=ink)
        self._sync_label_id = self.create_text(0, 0, anchor="w", text=self._sync_text, font=fonts["body"], fill=ink)
        self.slider = Slider(self, s, round(100 * s), brightness_var, 1, 100, 1,
                             on_release=self._brightness_released, fg=ink, bg=self._bg_hex)
        self.toggle = Toggle(self, s, sync_var, command=self._sync_toggled, fg=ink, bg=self._bg_hex)
        brightness_var.trace_add("write", lambda *_: self._brightness_changed())
        self._update_value()
        self.resize(self.W, self.H, False)

    def _brightness(self) -> float:
        try:
            return float(self.brightness_var.get())
        except (tk.TclError, ValueError):
            return 100.0

    def _update_value(self) -> None:
        self.itemconfig(self._value_id, text=f"{int(round(self._brightness()))}%")

    def _brightness_released(self) -> None:
        if self.on_brightness:
            self.on_brightness()

    def _sync_toggled(self) -> None:
        if self.on_sync:
            self.on_sync()

    def _brightness_changed(self) -> None:
        self._fade_token += 1
        target = stage_color(self._light, self._brightness()) if self._light is not None else STAGE_IDLE
        self._target_bg = target
        self._update_value()
        self._apply_colors(ink_for(target), target)

    def _apply_colors(self, ink: str, bg: str) -> None:
        self._ink, self._bg_hex = ink, bg
        self.configure(bg=bg)
        for item in (self._title_id, self._subtitle_id, self._device_id,
                     self._bright_label_id, self._value_id, self._sync_label_id):
            self.itemconfig(item, fill=ink)
        self.slider.set_colors(ink, bg)
        self.toggle.set_colors(ink, bg)
        if self._cover is None:
            self._placeholder_key = None
            self._render_cover(high=True)

    def set_content(self, title: str, subtitle: str, device: str, color, cover: Image.Image | None) -> None:
        self.set_text(title, subtitle, device)
        self.set_color(color)
        self.set_cover(cover)

    def set_text(self, title: str, subtitle: str, device: str) -> None:
        self._title = title or ""
        self._subtitle = subtitle or ""
        self._device = device or ""
        self._layout()

    def set_sync_label(self, text: str) -> None:
        self._sync_text = text
        self.itemconfig(self._sync_label_id, text=text)

    def set_color(self, rgb_or_None) -> None:
        self._light = tuple(rgb_or_None) if rgb_or_None is not None else None
        target = stage_color(self._light, self._brightness()) if self._light is not None else STAGE_IDLE
        target_ink = ink_for(target)
        if target == self._target_bg:
            if self._bg_hex != target:
                return
            self._apply_colors(target_ink, target)
            return
        self._target_bg = target
        self._fade_token += 1
        token = self._fade_token
        start = self._bg_hex
        self._apply_colors(target_ink, start)

        def apply(t: float) -> None:
            if token != self._fade_token:
                return
            self._apply_colors(target_ink, to_hex(mix(to_rgb(start), to_rgb(target), t)))

        _animate(self, 0.0, 1.0, apply, frames=9, delay=22)

    def set_cover(self, cover: Image.Image | None) -> None:
        self._cover = cover
        self._render_cover(high=True)

    def resize(self, width: float, height: float, compact: bool) -> None:
        width, height = round(width), round(height)
        if self._laid_out and (width, height, compact) == (self.W, self.H, self._compact):
            return
        self.W, self.H, self._compact = width, height, compact
        self.configure(width=width, height=height)
        self._layout(preview=True)

    def finish_resize(self) -> None:
        self._render_cover(high=True)

    def _subtitle_lines(self, font: tkfont.Font, max_w: float, max_lines: int) -> list[str]:
        if not self._subtitle:
            return []
        if "\n" in self._subtitle:
            return [fit_text(line, font, max_w) for line in self._subtitle.split("\n") if line]
        return wrap_text(self._subtitle, font, max_w, max_lines)

    def _layout(self, preview: bool = False) -> None:
        self._laid_out = True
        if self._compact:
            self._layout_compact(preview)
        else:
            self._layout_tall(preview)

    def _render_cover(self, high: bool = True) -> None:
        x, y, size = self._cover_rect
        if size <= 0:
            return
        self.coords(self._cover_id, x, y)
        if self._cover is not None:
            key = (id(self._cover), size, high)
            if key == self._cover_key and self._cover_photo is not None:
                return
            resample = Image.LANCZOS if high else Image.BILINEAR
            image = ImageOps.fit(self._cover.convert("RGB"), (size, size), resample)
            photo = ImageTk.PhotoImage(image)
            self._cover_photo = photo
            self._cover_key = key
            self._placeholder_key = None
            self.itemconfig(self._cover_id, image=photo)
            return
        key = (size, self._bg_hex, self._ink)
        if key == self._placeholder_key and self._cover_photo is not None:
            return
        fill = tuple(round(v) for v in mix(self._bg_hex, self._ink, 0.08))
        image = Image.new("RGBA", (size, size), fill + (255,))
        note_px = max(1, round(size * 0.38))
        tint = tuple(round(v) for v in mix(self._bg_hex, self._ink, 0.35))
        note = Image.new("RGBA", (note_px, note_px), tint + (255,))
        note.putalpha(logo_mask(note_px))
        offset = (size - note_px) // 2
        image.alpha_composite(note, (offset, offset))
        photo = ImageTk.PhotoImage(image.convert("RGB"))
        self._cover_photo = photo
        self._placeholder_key = key
        self._cover_key = None
        self.itemconfig(self._cover_id, image=photo)

    def _layout_tall(self, preview: bool) -> None:
        s, W, H = self.s, self.W, self.H
        pad = 28 * s
        title_font, body_font, small_font = (self._font_objs[name] for name in ("title", "body", "small"))
        max_w = max(1, W - 2 * pad)
        title_lines = wrap_text(self._title, title_font, max_w, 2)
        sub_lines = self._subtitle_lines(body_font, max_w, 3)
        device_line = fit_text(self._device, small_font, max_w) if self._device else ""
        title_ls = title_font.metrics("linespace")
        body_ls = body_font.metrics("linespace")
        small_ls = small_font.metrics("linespace")
        title_h = len(title_lines) * title_ls
        sub_h = len(sub_lines) * body_ls
        gap = 4 * s if title_lines and sub_lines else 0
        device_h = 10 * s + small_ls if device_line else 0
        slider_h = round(30 * s)
        toggle_h = round(26 * s)
        toggle_w = round(42 * s)
        sync_top = H - pad - toggle_h
        slider_bottom = sync_top - 16 * s
        slider_top = slider_bottom - slider_h
        label_top = slider_top - body_ls
        side = min(max_w, H - 2 * pad - 236 * s, 640 * s)
        side = max(96 * s, side)
        max_side = label_top - pad - 20 * s - (title_h + gap + sub_h + device_h)
        side = max(96 * s, min(side, max_side))
        side = max(1, round(side))
        self._cover_rect = (round(pad), round(pad), side)
        text_x = round(pad)
        text_top = round(pad + side + 20 * s)
        title_y = text_top
        sub_y = title_y + title_h + gap
        device_y = sub_y + sub_h + 10 * s
        self.itemconfig(self._title_id, text="\n".join(title_lines),
                        state="normal" if title_lines else "hidden")
        self.coords(self._title_id, text_x, title_y)
        self.itemconfig(self._subtitle_id, text="\n".join(sub_lines),
                        state="normal" if sub_lines else "hidden")
        self.coords(self._subtitle_id, text_x, sub_y)
        self.itemconfig(self._device_id, text=device_line,
                        state="normal" if device_line else "hidden")
        self.coords(self._device_id, text_x, device_y)
        label_y = label_top + body_ls / 2
        self.itemconfig(self._bright_label_id, state="normal")
        self.coords(self._bright_label_id, pad, label_y)
        self.itemconfig(self._value_id, state="normal")
        self.coords(self._value_id, W - pad, label_y)
        self.slider.place(x=round(pad), y=round(slider_top), width=max(1, round(W - 2 * pad)),
                          height=slider_h)
        self.toggle.place(x=round(W - pad - toggle_w), y=round(sync_top),
                          width=toggle_w, height=toggle_h)
        self.itemconfig(self._sync_label_id, state="normal")
        self.coords(self._sync_label_id, pad, sync_top + toggle_h / 2)
        self._render_cover(high=not preview)

    def _layout_compact(self, preview: bool) -> None:
        s, W, H = self.s, self.W, self.H
        pad = 20 * s
        title_font, body_font, small_font = (self._font_objs[name] for name in ("title", "body", "small"))
        title_ls = title_font.metrics("linespace")
        body_ls = body_font.metrics("linespace")
        cover_side = round(92 * s)
        self._cover_rect = (round(pad), round(pad), cover_side)
        text_x = round(pad + 92 * s + 16 * s)
        max_w = max(1, W - text_x - pad)
        title_line = fit_text(self._title, title_font, max_w) if self._title else ""
        if "\n" in self._subtitle:
            first_sub = self._subtitle.split("\n")[0]
            sub_lines = [fit_text(first_sub, body_font, max_w)] if first_sub else []
        else:
            sub_lines = self._subtitle_lines(body_font, max_w, 2)
        device_line = fit_text(self._device, small_font, max_w) if self._device else ""
        y = pad
        self.itemconfig(self._title_id, text=title_line, state="normal" if title_line else "hidden")
        self.coords(self._title_id, text_x, y)
        if title_line:
            y += title_ls
        if sub_lines and title_line:
            y += 4 * s
        self.itemconfig(self._subtitle_id, text="\n".join(sub_lines),
                        state="normal" if sub_lines else "hidden")
        self.coords(self._subtitle_id, text_x, y)
        if sub_lines:
            y += len(sub_lines) * body_ls
        if device_line:
            y += 10 * s
        self.itemconfig(self._device_id, text=device_line, state="normal" if device_line else "hidden")
        self.coords(self._device_id, text_x, y)
        row_h = round(30 * s)
        toggle_w, toggle_h = round(42 * s), round(26 * s)
        row_bottom = H - pad
        row_center = row_bottom - row_h / 2
        toggle_x = W - pad - toggle_w
        self.toggle.place(x=round(toggle_x), y=round(row_center - toggle_h / 2),
                          width=toggle_w, height=toggle_h)
        value_right = toggle_x - 12 * s
        self.itemconfig(self._bright_label_id, state="normal")
        self.coords(self._bright_label_id, pad, row_center)
        self.itemconfig(self._value_id, state="normal")
        self.coords(self._value_id, value_right, row_center)
        label_w = body_font.measure("Brightness")
        value_w = body_font.measure("100%")
        slider_x = round(pad + label_w + 12 * s)
        slider_right = round(value_right - value_w - 12 * s)
        slider_w = max(1, slider_right - slider_x)
        slider_top = row_center - row_h / 2
        self.slider.place(x=slider_x, y=round(slider_top), width=slider_w, height=row_h)
        self.itemconfig(self._sync_label_id, state="hidden")
        self._render_cover(high=not preview)
