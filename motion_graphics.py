#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ahsin Akhlaq - motion graphics factory.

Renders the channel's clean "studio UI" branding entirely with Pillow and
pipes the frames straight into ffmpeg, so it behaves the same on Windows and
on the Ubuntu GitHub runners (no extra binaries, no browser, no GPU):

  * intro       - episode title card + subscribe / bell animation
  * outro       - like / comment / share + subscribe animation
  * motion cards - transparent lower-third typography overlays for the body

Public API
----------
build_branding(workdir, w, h, fps, title, pillar) -> dict
plan_cards(narration, title, pillar, video_dur, offset, short) -> list[dict]
render_cards(specs, workdir, w, h, pillar) -> list[dict]
overlay_cards(video_in, video_out, cards, fps, preset, crf)
concat_videos(files, out_mp4, fps, preset, crf)
concat_audio(files, out_mp3)
shift_srt(src, dst, offset)

CLI
---
python motion_graphics.py --test
"""
from __future__ import annotations

import math
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ------------------------------------------------------------------ palette
INK = (15, 23, 42)
INK_SOFT = (30, 41, 59)
MUTED = (100, 116, 139)
MUTED_LIGHT = (148, 163, 184)
LINE = (226, 232, 240)
PAPER = (255, 255, 255)
PANEL = (248, 250, 252)
RED = (255, 0, 51)
GREEN = (16, 185, 129)
BLUE = (56, 189, 248)
VIOLET = (167, 139, 250)
AMBER = (245, 158, 11)

CHANNEL = "Ahsin Akhlaq"
HANDLE = "@ahsin-ikhlaq"
TAGLINE = "UNIVERSE  ·  MIND  ·  PHYSICS  ·  HISTORY  ·  BIOLOGY"

PILLAR_LABEL = {
    "cosmos": "COSMOS",
    "mind": "MIND",
    "brain": "BRAIN",
    "physics": "PHYSICS",
    "history": "HISTORY",
    "biology": "BIOLOGY",
}
PILLAR_COLOR = {
    "cosmos": BLUE,
    "mind": VIOLET,
    "brain": (251, 146, 60),
    "physics": (45, 212, 191),
    "history": (234, 179, 8),
    "biology": (74, 222, 128),
}

FFMPEG = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE_BIN", "ffprobe")

# ------------------------------------------------------------------ helpers


def _clamp01(x: float) -> float:
    return 0.0 if x < 0 else (1.0 if x > 1 else x)


def _seg(t: float, a: float, b: float) -> float:
    if b <= a:
        return 1.0 if t >= b else 0.0
    return _clamp01((t - a) / (b - a))


def _ease_out(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def _ease_io(t: float) -> float:
    return 3 * t * t - 2 * t * t * t


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _mix(c1, c2, t):
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))


_FONTS: dict[tuple[int, bool], ImageFont.FreeTypeFont] = {}


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Resolve a UI font on Windows, Linux (GitHub runners) and macOS."""
    size = max(6, int(size))
    key = (size, bold)
    if key in _FONTS:
        return _FONTS[key]
    env = os.environ.get("MOTION_FONT_BOLD" if bold else "MOTION_FONT", "").strip()
    candidates = []
    if env:
        candidates.append(env)
    if os.name == "nt":
        candidates += [
            "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        ]
    candidates += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSans-Bold.ttf" if bold
        else "/usr/share/fonts/opentype/noto/NotoSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold
        else "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for path in candidates:
        try:
            if Path(path).exists():
                f = ImageFont.truetype(path, size)
                _FONTS[key] = f
                return f
        except Exception:
            continue
    f = ImageFont.load_default()
    _FONTS[key] = f
    return f


def _text_w(d, text, fnt):
    return d.textlength(text, font=fnt)


def _wrap(d, text: str, fnt, max_w: float) -> list[str]:
    words = str(text).split()
    if not words:
        return []
    lines, cur = [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if not cur or _text_w(d, test, fnt) <= max_w:
            cur = test
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _ellipsize(d, text: str, fnt, max_w: float) -> str:
    text = text.strip()
    if _text_w(d, text, fnt) <= max_w:
        return text
    while text and _text_w(d, text + "…", fnt) > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def _fit_text(d, text: str, max_w: float, max_lines: int, start: int,
              min_size: int, bold: bool = True):
    """Shrink until the text fits max_lines, then ellipsize the last line."""
    size = int(start)
    while size > min_size:
        f = font(size, bold)
        lines = _wrap(d, text, f, max_w)
        if len(lines) <= max_lines:
            return f, lines
        size -= 2
    f = font(min_size, bold)
    lines = _wrap(d, text, f, max_w)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _ellipsize(d, lines[-1], f, max_w)
    return f, lines


def _tracked(d, xy, text: str, fnt, fill, tracking: float = 2.0):
    x, y = xy
    for ch in text:
        d.text((x, y), ch, font=fnt, fill=fill)
        x += _text_w(d, ch, fnt) + tracking


def _tracked_w(d, text: str, fnt, tracking: float = 2.0) -> float:
    return sum(_text_w(d, ch, fnt) for ch in text) + tracking * max(0, len(text) - 1)


# ------------------------------------------------------------------ icons


def _icon_heart(d, cx, cy, s, color):
    r = s * 0.26
    d.ellipse([cx - s * 0.48, cy - s * 0.36, cx - s * 0.48 + 2 * r, cy - s * 0.36 + 2 * r], fill=color)
    d.ellipse([cx + s * 0.48 - 2 * r, cy - s * 0.36, cx + s * 0.48, cy - s * 0.36 + 2 * r], fill=color)
    d.polygon([(cx - s * 0.50, cy - s * 0.10), (cx + s * 0.50, cy - s * 0.10),
               (cx, cy + s * 0.52)], fill=color)


def _icon_bell(d, cx, cy, s, color):
    d.pieslice([cx - s * 0.46, cy - s * 0.52, cx + s * 0.46, cy + s * 0.34],
               180, 360, fill=color)
    d.rectangle([cx - s * 0.46, cy - s * 0.10, cx + s * 0.46, cy + s * 0.16], fill=color)
    d.ellipse([cx - s * 0.12, cy + s * 0.18, cx + s * 0.12, cy + s * 0.42], fill=color)
    d.ellipse([cx - s * 0.07, cy - s * 0.66, cx + s * 0.07, cy - s * 0.52], fill=color)


def _icon_comment(d, cx, cy, s, color):
    d.rounded_rectangle([cx - s * 0.50, cy - s * 0.46, cx + s * 0.50, cy + s * 0.26],
                        radius=s * 0.18, fill=color)
    d.polygon([(cx - s * 0.24, cy + s * 0.18), (cx - s * 0.02, cy + s * 0.18),
               (cx - s * 0.26, cy + s * 0.50)], fill=color)


def _icon_share(d, cx, cy, s, color):
    pts = [(cx - s * 0.34, cy), (cx + s * 0.28, cy - s * 0.34), (cx + s * 0.28, cy + s * 0.34)]
    lw = max(2, int(s * 0.10))
    d.line([pts[0], pts[1]], fill=color, width=lw)
    d.line([pts[0], pts[2]], fill=color, width=lw)
    for px, py in pts:
        r = s * 0.14
        d.ellipse([px - r, py - r, px + r, py + r], fill=color)


def _icon_check(d, cx, cy, s, color, width=None):
    lw = width or max(2, int(s * 0.18))
    d.line([(cx - s * 0.34, cy + s * 0.02), (cx - s * 0.08, cy + s * 0.30)],
           fill=color, width=lw, joint="curve")
    d.line([(cx - s * 0.08, cy + s * 0.30), (cx + s * 0.38, cy - s * 0.28)],
           fill=color, width=lw, joint="curve")


def _icon_play(d, cx, cy, s, color):
    d.polygon([(cx - s * 0.30, cy - s * 0.42), (cx - s * 0.30, cy + s * 0.42),
               (cx + s * 0.44, cy)], fill=color)


def _icon_arrow(d, cx, cy, s, color):
    lw = max(2, int(s * 0.13))
    d.line([(cx - s * 0.40, cy), (cx + s * 0.30, cy)], fill=color, width=lw)
    d.line([(cx + s * 0.02, cy - s * 0.30), (cx + s * 0.32, cy)], fill=color, width=lw)
    d.line([(cx + s * 0.02, cy + s * 0.30), (cx + s * 0.32, cy)], fill=color, width=lw)


# ------------------------------------------------------------------ primitives


def _avatar(size: int, accent) -> Image.Image:
    key = ("avatar", int(size), tuple(accent))
    cached = _IMG_CACHE.get(key)
    if cached is not None:
        return cached
    size = max(8, int(size))
    grad = Image.new("RGB", (size, size))
    gd = ImageDraw.Draw(grad)
    c1, c2 = (17, 24, 39), accent
    for y in range(size):
        gd.line([(0, y), (size, y)], fill=_mix(c1, c2, y / max(1, size - 1)))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    d.text((size / 2, size / 2 + size * 0.02), "A", font=font(int(size * 0.46), True),
           fill=(255, 255, 255, 255), anchor="mm")
    _IMG_CACHE[key] = img
    return img


_IMG_CACHE: dict = {}
_BG_CACHE: dict = {}


def _background(w: int, h: int) -> Image.Image:
    key = ("bg", w, h)
    if key in _BG_CACHE:
        return _BG_CACHE[key]
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    top, bot = (249, 251, 253), (231, 237, 245)
    for y in range(h):
        d.line([(0, y), (w, y)], fill=_mix(top, bot, y / max(1, h - 1)))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([-0.28 * w, -0.40 * h, 0.42 * w, 0.34 * h], fill=BLUE + (36,))
    gd.ellipse([0.62 * w, 0.58 * h, 1.26 * w, 1.30 * h], fill=VIOLET + (32,))
    gd.ellipse([0.46 * w, -0.34 * h, 1.14 * w, 0.24 * h], fill=(45, 212, 191) + (20,))
    glow = glow.filter(ImageFilter.GaussianBlur(max(40, int(min(w, h) * 0.10))))
    out = Image.alpha_composite(img.convert("RGBA"), glow)
    _BG_CACHE[key] = out
    return out


def _shadow(cw: int, ch: int, radius: int, blur: int) -> Image.Image:
    pad = blur * 2
    img = Image.new("RGBA", (cw + pad * 2, ch + pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([pad, pad + blur * 0.45, pad + cw, pad + ch + blur * 0.45],
                        radius=radius, fill=(15, 23, 42, 64))
    return img.filter(ImageFilter.GaussianBlur(blur))


def _cursor_img(alpha: float = 1.0) -> Image.Image:
    pts = [(4, 2), (4, 28), (11, 21), (17, 34), (22, 32), (16, 19), (26, 19)]
    cur = Image.new("RGBA", (40, 46), (0, 0, 0, 0))
    cd = ImageDraw.Draw(cur)
    cd.polygon([(p[0] + 2, p[1] + 2) for p in pts], fill=(0, 0, 0, int(70 * alpha)))
    cd.polygon(pts, fill=(17, 24, 39, int(255 * alpha)), outline=(255, 255, 255, int(255 * alpha)))
    return cur


def _draw_cursor(layer, x, y, alpha=1.0):
    if alpha <= 0:
        return
    layer.alpha_composite(_cursor_img(alpha), (int(x) - 4, int(y) - 2))


def _ripple(layer, x, y, p: float, color=BLUE):
    if p <= 0 or p >= 1:
        return
    r = 6 + 30 * _ease_out(p)
    a = int(190 * (1 - p))
    ImageDraw.Draw(layer).ellipse([x - r, y - r, x + r, y + r],
                                  outline=color + (a,), width=3)


def _pill(d, box, text, fnt, fg, bg, outline=None):
    x1, y1, x2, y2 = box
    radius = (y2 - y1) / 2
    d.rounded_rectangle(box, radius=radius, fill=bg, outline=outline,
                        width=2 if outline else 0)
    d.text(((x1 + x2) / 2, (y1 + y2) / 2 + 1), text, font=fnt, fill=fg, anchor="mm")


def _sub_button(d, box, subscribed: bool, fnt, accent=RED, scale=1.0):
    x1, y1, x2, y2 = box
    if scale != 1.0:
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        w2, h2 = (x2 - x1) * scale / 2, (y2 - y1) * scale / 2
        x1, y1, x2, y2 = cx - w2, cy - h2, cx + w2, cy + h2
    if subscribed:
        d.rounded_rectangle([x1, y1, x2, y2], radius=(y2 - y1) / 2, fill=INK)
        label = "SUBSCRIBED"
        tw = _text_w(d, label, fnt)
        icon = (y2 - y1) * 0.34
        total = tw + icon * 1.5
        sx = (x1 + x2) / 2 - total / 2
        _icon_check(d, sx + icon * 0.5, (y1 + y2) / 2, icon, (255, 255, 255))
        d.text((sx + icon * 1.5, (y1 + y2) / 2 + 1), label, font=fnt,
               fill=(255, 255, 255), anchor="lm")
    else:
        d.rounded_rectangle([x1, y1, x2, y2], radius=(y2 - y1) / 2, fill=RED)
        d.text(((x1 + x2) / 2, (y1 + y2) / 2 + 1), "SUBSCRIBE", font=fnt,
               fill=(255, 255, 255), anchor="mm")


def _bell_button(d, box, active: bool, fnt, accent, shake: float = 0.0):
    x1, y1, x2, y2 = box
    r = (y2 - y1) / 2
    if active:
        d.rounded_rectangle(box, radius=r, fill=accent)
        _icon_bell(d, (x1 + x2) / 2 + shake, (y1 + y2) / 2, (y2 - y1) * 0.48, (255, 255, 255))
    else:
        d.rounded_rectangle(box, radius=r, fill=(241, 245, 249), outline=LINE, width=2)
        _icon_bell(d, (x1 + x2) / 2 + shake, (y1 + y2) / 2, (y2 - y1) * 0.48, MUTED)


# ------------------------------------------------------------------ frames


def _encode_frames(out_mp4: Path, w: int, h: int, fps: int, n_frames: int,
                   frame_fn, preset="fast", crf="20"):
    cmd = [
        FFMPEG, "-y", "-f", "rawvideo", "-vcodec", "rawvideo",
        "-s", f"{w}x{h}", "-pix_fmt", "rgb24", "-r", str(fps), "-i", "-",
        "-an", "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for i in range(n_frames):
            frame = frame_fn(i / float(fps))
            proc.stdin.write(frame.convert("RGB").tobytes())
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.wait()
    if proc.returncode != 0 or not Path(out_mp4).exists():
        raise RuntimeError(f"ffmpeg failed while encoding {out_mp4}")
    return n_frames / float(fps)


def _probe_duration(path) -> float:
    out = subprocess.check_output(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)]).decode().strip()
    return float(out)


# ------------------------------------------------------------------ intro card


def _intro_layout(w, h):
    portrait = h > w
    # Portrait frames are 1080 wide but 1920 tall: a desktop-scale UI looks
    # tiny, so the whole card is drawn ~30% larger.
    u = (w / 830.0) if portrait else (min(w, h) / 1080.0)
    if portrait:
        cw, ch = int(w * 0.90), int(h * 0.74)
    else:
        cw, ch = int(w * 0.885), int(h * 0.72)
    return portrait, u, cw, ch


def _intro_card(w, h, title, pillar, accent):
    portrait, u, cw, ch = _intro_layout(w, h)
    label = PILLAR_LABEL.get(pillar, "COSMOS")
    card = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    d = ImageDraw.Draw(card)
    radius = int(34 * u)
    bar = int(62 * u) if not portrait else int(56 * u)
    pad = int(64 * u) if not portrait else int(50 * u)

    # card + browser bar
    d.rounded_rectangle([0, 0, cw - 1, ch - 1], radius=radius, fill=PAPER)
    bar_img = Image.new("RGBA", (cw, bar + radius), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bar_img)
    bd.rounded_rectangle([0, 0, cw - 1, bar + radius], radius=radius, fill=(250, 251, 253, 255))
    bd.rectangle([0, bar, cw - 1, bar + radius], fill=(0, 0, 0, 0))
    card.alpha_composite(bar_img, (0, 0))
    d.line([0, bar, cw, bar], fill=LINE, width=1)

    # traffic lights + address pill
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        r = int(6 * u)
        cx = int(26 * u) + i * int(20 * u)
        d.ellipse([cx - r, bar / 2 - r, cx + r, bar / 2 + r], fill=c)
    pill_x = int(92 * u)
    pill_w = int(min(cw * 0.42, 360 * u))
    pill_h = int(24 * u)
    d.rounded_rectangle([pill_x, (bar - pill_h) / 2, pill_x + pill_w, (bar + pill_h) / 2],
                        radius=pill_h / 2, fill=(240, 243, 247))
    d.text((pill_x + int(14 * u), bar / 2 + 1), "ahsin-studio / new-episode",
           font=font(int(12 * u)), fill=MUTED, anchor="lm")

    # accent hairline under the bar
    d.rectangle([0, bar + 1, cw, bar + int(3 * u)],
                fill=_mix(accent, PAPER, 0.55))

    # ---------------- left column: episode title
    x = pad
    y = bar + int(54 * u)
    d.ellipse([x, y + int(5 * u), x + int(9 * u), y + int(14 * u)], fill=accent)
    _tracked(d, (x + int(19 * u), y), "NEW EPISODE", font(int(14 * u), True),
             accent, tracking=int(3 * u))

    y += int(40 * u)
    left_w = (cw - pad * 2 - int(60 * u)) if portrait else int(cw * 0.52) - pad
    title = (title or "A new episode").strip()
    if len(title) > 120:
        title = title[:117].rstrip() + "…"
    t_size = int(64 * u) if portrait else int(60 * u)
    tf, lines = _fit_text(d, title, left_w, 3 if portrait else 2, t_size, int(38 * u))
    line_h = int(tf.size * 1.16)
    for i, line in enumerate(lines):
        d.text((x, y + i * line_h), line, font=tf, fill=INK)

    y += line_h * len(lines) + int(22 * u)
    sub = f"{CHANNEL.upper()}  ·  {label}"
    d.text((x, y), sub, font=font(int(20 * u), True), fill=MUTED)

    # divider
    y += int(46 * u)
    d.line([x, y, x + left_w, y], fill=LINE, width=1)

    # progress row
    y += int(34 * u)
    d.text((x, y), "Episode render", font=font(int(17 * u)), fill=MUTED)
    pct_pos = (x + left_w, y)
    bar_y = y + int(34 * u)
    bar_h = int(9 * u)
    d.rounded_rectangle([x, bar_y, x + left_w, bar_y + bar_h],
                        radius=bar_h / 2, fill=(229, 231, 235))
    prog = (x, bar_y, x + left_w, bar_y + bar_h)

    # meta chips
    chip_y = bar_y + int(40 * u)
    chip_f = font(int(12 * u), True)
    cx = x
    for txt in ("4K", "ENGLISH", "DAILY"):
        tw = _text_w(d, txt, chip_f)
        bw = tw + int(26 * u)
        d.rounded_rectangle([cx, chip_y, cx + bw, chip_y + int(26 * u)],
                            radius=int(13 * u), fill=(241, 245, 249))
        d.text((cx + bw / 2, chip_y + int(13 * u)), txt, font=chip_f,
               fill=MUTED, anchor="mm")
        cx += bw + int(9 * u)

    # ---------------- right column: channel / subscribe panel
    if portrait:
        pw = cw - pad * 2
        px = pad
        py = chip_y + int(60 * u)
        ph = ch - py - int(44 * u)
    else:
        pw = int(cw * 0.33)
        ph = ch - bar - int(2 * 44 * u)
        px = cw - pad - pw
        py = bar + int(44 * u)
    d.rounded_rectangle([px, py, px + pw, py + ph], radius=int(26 * u),
                        fill=PANEL, outline=LINE, width=2)

    av = int(92 * u) if not portrait else int(96 * u)
    av_img = _avatar(av, accent)
    card.alpha_composite(av_img, (px + int(38 * u), py + int(38 * u)))
    name_x = px + int(38 * u) + av + int(20 * u)
    d.text((name_x, py + int(38 * u) + av * 0.30), CHANNEL, font=font(int(30 * u), True),
           fill=INK, anchor="lm")
    d.text((name_x, py + int(38 * u) + av * 0.72), HANDLE, font=font(int(19 * u)),
           fill=MUTED, anchor="lm")

    y2 = py + int(38 * u) + av + int(30 * u)
    d.line([px + int(38 * u), y2, px + pw - int(38 * u), y2], fill=LINE, width=1)

    y2 += int(26 * u)
    _tracked(d, (px + int(38 * u), y2), "JOIN THE CURIOUS", font(int(12 * u), True),
             MUTED_LIGHT, tracking=int(2 * u))

    y2 += int(34 * u)
    sub_h = int(62 * u) if not portrait else int(76 * u)
    bell_w = sub_h
    gap = int(12 * u)
    sub_box = (px + int(38 * u), y2, px + pw - int(38 * u) - bell_w - gap, y2 + sub_h)
    bell_box = (px + pw - int(38 * u) - bell_w, y2, px + pw - int(38 * u), y2 + sub_h)

    y2 += sub_h + int(30 * u)
    if portrait:
        # stats fill the space between the subscribe block and the tagline
        stats = (("6", "FIELDS"), ("4K", "VIDEO"), ("DAILY", "DROPS"))
        sy = y2 + int(8 * u)
        col_w = (pw - int(76 * u)) / 3
        for i, (big, lab) in enumerate(stats):
            cxx = px + int(38 * u) + col_w * (i + 0.5)
            d.text((cxx, sy + int(18 * u)), big, font=font(int(22 * u), True),
                   fill=INK, anchor="mm")
            d.text((cxx, sy + int(46 * u)), lab, font=font(int(10 * u), True),
                   fill=MUTED_LIGHT, anchor="mm")
    else:
        rows = ["New deep dive every day", "Science that respects you", "Made for curious minds"]
        rf = font(int(16 * u))
        for i, txt in enumerate(rows):
            ry = y2 + i * int(34 * u)
            d.ellipse([px + int(40 * u), ry + int(2 * u), px + int(56 * u), ry + int(18 * u)],
                      fill=_mix(accent, PAPER, 0.80))
            _icon_check(d, px + int(48 * u), ry + int(10 * u), int(10 * u), accent,
                        width=max(1, int(2 * u)))
            d.text((px + int(68 * u), ry + int(10 * u)), txt, font=rf, fill=INK_SOFT, anchor="lm")

    # dashboard stats near the bottom of the panel (landscape has room; the
    # portrait panel is already full with the subscribe block)
    if not portrait:
        stats = (("6", "FIELDS"), ("4K", "VIDEO"), ("DAILY", "DROPS"))
        sy = py + ph - int(120 * u)
        d.line([px + int(38 * u), sy - int(12 * u), px + pw - int(38 * u), sy - int(12 * u)],
               fill=LINE, width=1)
        col_w = (pw - int(76 * u)) / 3
        for i, (big, lab) in enumerate(stats):
            cxx = px + int(38 * u) + col_w * (i + 0.5)
            d.text((cxx, sy + int(18 * u)), big, font=font(int(22 * u), True), fill=INK, anchor="mm")
            d.text((cxx, sy + int(46 * u)), lab, font=font(int(10 * u), True),
                   fill=MUTED_LIGHT, anchor="mm")

    # tagline at the bottom of the panel
    tag_f = font(int(11 * u), True)
    tag_y = py + ph - int(30 * u)
    tw = _tracked_w(d, TAGLINE, tag_f, tracking=int(1.2 * u))
    if tw < pw - int(50 * u):
        _tracked(d, (px + (pw - tw) / 2, tag_y), TAGLINE, tag_f, MUTED_LIGHT,
                 tracking=int(1.2 * u))

    # giant faint pillar wordmark fills the lower-left of the landscape card
    if not portrait:
        d.text((pad, ch - int(38 * u)), label, font=font(int(150 * u), True),
               fill=(243, 246, 250), anchor="ls")

    # footer inside the card
    d.text((pad, ch - int(26 * u)), "youtube.com/" + HANDLE, font=font(int(12 * u)),
           fill=MUTED_LIGHT, anchor="lm")

    geo = {
        "sub": sub_box,
        "bell": bell_box,
        "prog": prog,
        "pct": pct_pos,
        "ready": (cw - pad - int(120 * u), ch - int(56 * u),
                  cw - pad, ch - int(32 * u)),
    }
    return card, geo, (cw, ch), radius


def render_intro(out_mp4, w, h, fps, title="", pillar="cosmos", duration=None):
    portrait, u, cw, ch = _intro_layout(w, h)
    dur = float(duration or (3.4 if portrait else 5.4))
    accent = PILLAR_COLOR.get(pillar, BLUE)
    bg = _background(w, h)
    card, geo, (cw, ch), radius = _intro_card(w, h, title, pillar, accent)
    shadow = _shadow(cw, ch, radius, int(26 * u))
    cx, cy = (w - cw) // 2, (h - ch) // 2

    click_t = dur * 0.46
    bell_t = dur * 0.58
    ready_t = dur * 0.72
    prog_end = dur * 0.42
    exit_t = dur * 0.78

    sub_box = geo["sub"]
    bell_box = geo["bell"]
    sub_c = ((sub_box[0] + sub_box[2]) / 2, (sub_box[1] + sub_box[3]) / 2)
    bell_c = ((bell_box[0] + bell_box[2]) / 2, (bell_box[1] + bell_box[3]) / 2)
    start_pt = (w - int(70 * u), h - int(70 * u))
    end_pt = (w - int(40 * u), h + int(30 * u))
    f_sub = font(int(20 * u), True)
    f_pct = font(int(16 * u), True)
    f_ready = font(int(12 * u), True)

    def frame(t):
        frame_img = bg.copy()
        k = _ease_out(_seg(t, 0.0, 0.55))
        off = int((1 - k) * 46 * u)
        frame_img.alpha_composite(shadow, (cx - int(26 * u), cy + off - int(26 * u)))

        dyn = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        dd = ImageDraw.Draw(dyn)

        # progress
        p = _ease_out(_seg(t, 0.25, prog_end))
        x1, y1, x2, y2 = geo["prog"]
        if p > 0:
            fill_w = max(y2 - y1, int((x2 - x1) * p))
            dd.rounded_rectangle([x1, y1, x1 + fill_w, y2], radius=(y2 - y1) / 2, fill=accent)
        dd.text((geo["pct"][0], geo["pct"][1]), f"{int(p * 100)}%", font=f_pct,
                fill=INK_SOFT, anchor="ra")

        # subscribe button + bell
        subscribed = t >= click_t
        pop = 1.0
        if subscribed:
            pop = 0.94 + 0.06 * _ease_out(_seg(t, click_t, click_t + 0.22))
        _sub_button(dd, sub_box, subscribed, f_sub, accent, scale=pop)

        shake = 0.0
        if bell_t <= t <= bell_t + 0.55:
            rt = (t - bell_t) / 0.55
            shake = math.sin(rt * 34) * 5 * u * (1 - rt)
        _bell_button(dd, bell_box, t >= bell_t, f_sub, accent, shake=shake)

        # "+1" bubble after subscribing
        if click_t + 0.10 <= t <= click_t + 1.05:
            rt = _seg(t, click_t + 0.10, click_t + 1.05)
            bx = sub_box[2] - int(30 * u)
            by = sub_box[1] - int(10 * u) - int(34 * u) * _ease_out(rt)
            alpha = int(255 * (1 - _ease_out(rt)))
            bw, bh = int(54 * u), int(28 * u)
            dd.rounded_rectangle([bx - bw / 2, by - bh / 2, bx + bw / 2, by + bh / 2],
                                 radius=bh / 2, fill=RED + (alpha,))
            dd.text((bx, by + 1), "+1", font=font(int(14 * u), True),
                    fill=(255, 255, 255, alpha), anchor="mm")

        # ready pill
        rp = _ease_out(_seg(t, ready_t, ready_t + 0.30))
        if rp > 0:
            rx1, ry1, rx2, ry2 = geo["ready"]
            dd.rounded_rectangle([rx1, ry1, rx2, ry2], radius=(ry2 - ry1) / 2,
                                 fill=GREEN + (int(240 * rp),))
            tw = _text_w(dd, "READY", f_ready)
            icon = int(12 * u)
            total = tw + icon * 1.7
            sx = (rx1 + rx2) / 2 - total / 2
            _icon_check(dd, sx + icon / 2, (ry1 + ry2) / 2, icon,
                        (255, 255, 255, int(255 * rp)))
            dd.text((sx + icon * 1.7, (ry1 + ry2) / 2 + 1), "READY", font=f_ready,
                    fill=(255, 255, 255, int(255 * rp)), anchor="lm")

        card_frame = card.copy()
        card_frame.alpha_composite(dyn)
        if k < 1:
            a = card_frame.getchannel("A").point(lambda v: int(v * k))
            card_frame.putalpha(a)
        frame_img.alpha_composite(card_frame, (cx, cy + off))

        # cursor
        if t >= 0.35:
            alpha = _ease_out(_seg(t, 0.35, 0.60))
            if t < 0.75:
                px_, py_ = start_pt
            elif t < click_t - 0.10:
                kk = _ease_io(_seg(t, 0.75, click_t - 0.10))
                px_ = _lerp(start_pt[0], cx + sub_c[0], kk)
                py_ = _lerp(start_pt[1], cy + sub_c[1], kk)
            elif t < bell_t - 0.08:
                kk = _ease_io(_seg(t, click_t, bell_t - 0.08))
                px_ = _lerp(cx + sub_c[0], cx + bell_c[0], kk)
                py_ = _lerp(cy + sub_c[1], cy + bell_c[1], kk)
            elif t < exit_t:
                px_, py_ = cx + bell_c[0], cy + bell_c[1]
            else:
                kk = _ease_io(_seg(t, exit_t, dur - 0.15))
                px_ = _lerp(cx + bell_c[0], end_pt[0], kk)
                py_ = _lerp(cy + bell_c[1], end_pt[1], kk)
                alpha *= (1 - kk)
            _draw_cursor(frame_img, px_, py_, alpha)
            _ripple(frame_img, cx + sub_c[0], cy + sub_c[1], _seg(t, click_t, click_t + 0.40))
            _ripple(frame_img, cx + bell_c[0], cy + bell_c[1], _seg(t, bell_t, bell_t + 0.40), accent)

        return frame_img

    return _encode_frames(Path(out_mp4), w, h, fps, int(round(dur * fps)), frame)


# ------------------------------------------------------------------ outro card


def _outro_layout(w, h):
    portrait = h > w
    u = (w / 830.0) if portrait else (min(w, h) / 1080.0)
    if portrait:
        cw, ch = int(w * 0.90), int(h * 0.60)
    else:
        cw, ch = int(w * 0.78), int(h * 0.64)
    return portrait, u, cw, ch


def _outro_card(w, h, title, pillar, accent):
    portrait, u, cw, ch = _outro_layout(w, h)
    card = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    d = ImageDraw.Draw(card)
    radius = int(34 * u)
    bar = int(58 * u)
    pad = int(60 * u) if not portrait else int(48 * u)

    d.rounded_rectangle([0, 0, cw - 1, ch - 1], radius=radius, fill=PAPER)
    bar_img = Image.new("RGBA", (cw, bar + radius), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bar_img)
    bd.rounded_rectangle([0, 0, cw - 1, bar + radius], radius=radius, fill=(250, 251, 253, 255))
    bd.rectangle([0, bar, cw - 1, bar + radius], fill=(0, 0, 0, 0))
    card.alpha_composite(bar_img, (0, 0))
    d.line([0, bar, cw, bar], fill=LINE, width=1)

    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        r = int(6 * u)
        cx = int(26 * u) + i * int(20 * u)
        d.ellipse([cx - r, bar / 2 - r, cx + r, bar / 2 + r], fill=c)
    pill_x = int(92 * u)
    pill_w = int(min(cw * 0.40, 330 * u))
    pill_h = int(24 * u)
    d.rounded_rectangle([pill_x, (bar - pill_h) / 2, pill_x + pill_w, (bar + pill_h) / 2],
                        radius=pill_h / 2, fill=(240, 243, 247))
    d.text((pill_x + int(14 * u), bar / 2 + 1), "ahsin-studio / wrap-up",
           font=font(int(12 * u)), fill=MUTED, anchor="lm")

    # channel chip in the bar
    chip_av = int(26 * u)
    chip_x = cw - pad - int(150 * u)
    card.alpha_composite(_avatar(chip_av, accent), (chip_x, int((bar - chip_av) / 2)))
    d.text((chip_x + chip_av + int(9 * u), bar / 2 - int(7 * u)), CHANNEL,
           font=font(int(13 * u), True), fill=INK_SOFT, anchor="lm")
    d.text((chip_x + chip_av + int(9 * u), bar / 2 + int(9 * u)), "youtube.com/" + HANDLE,
           font=font(int(9 * u)), fill=MUTED_LIGHT, anchor="lm")

    d.rectangle([0, bar + 1, cw, bar + int(3 * u)], fill=_mix(accent, PAPER, 0.55))

    # headline
    x = pad
    y = bar + int(54 * u)
    d.text((x, y), "Thanks for watching", font=font(int(54 * u) if not portrait else int(50 * u), True),
           fill=INK)
    y += int(72 * u) if not portrait else int(68 * u)
    sub = (title or "A new episode").strip()
    sf = font(int(19 * u))
    d.text((x, y), _ellipsize(d, sub, sf, cw - pad * 2), font=sf, fill=MUTED)

    y += int(40 * u)
    d.line([x, y, cw - pad, y], fill=LINE, width=1)

    # action tiles
    tiles = []
    if portrait:
        tw = cw - pad * 2
        th = int(120 * u)
        gap = int(16 * u)
        ty = y + int(34 * u)
        for i in range(3):
            tiles.append((pad, ty + i * (th + gap), pad + tw, ty + i * (th + gap) + th))
        actions_bottom = tiles[-1][3]
    else:
        gap = int(22 * u)
        tw = (cw - pad * 2 - gap * 2) // 3
        th = int(158 * u)
        ty = y + int(34 * u)
        for i in range(3):
            tx = pad + i * (tw + gap)
            tiles.append((tx, ty, tx + tw, ty + th))
        actions_bottom = ty + th

    # subscribe row (extra gap so the floating "+1" bubble never clips the tiles)
    sy = actions_bottom + int(64 * u)
    sub_h = int(58 * u) if not portrait else int(72 * u)
    bell_w = sub_h
    sg = int(10 * u)
    if portrait:
        sub_box = (pad, sy, cw - pad - bell_w - sg, sy + sub_h)
        bell_box = (cw - pad - bell_w, sy, cw - pad, sy + sub_h)
        d.text((cw / 2, sy + sub_h + int(26 * u)), "New episode every day",
               font=font(int(15 * u)), fill=MUTED, anchor="mm")
    else:
        sub_box = (pad, sy, pad + int(260 * u), sy + sub_h)
        bell_box = (sub_box[2] + sg, sy, sub_box[2] + sg + bell_w, sy + sub_h)
        note_f = font(int(18 * u))
        d.text((bell_box[2] + int(24 * u), sy + sub_h / 2 + 1),
               "New episode every day", font=note_f, fill=MUTED, anchor="lm")

    # footer tagline
    tag_f = font(int(11 * u), True)
    tag = TAGLINE
    twd = _tracked_w(d, tag, tag_f, tracking=int(1.2 * u))
    if twd < cw - pad * 2:
        _tracked(d, ((cw - twd) / 2, ch - int(28 * u)), tag, tag_f, MUTED_LIGHT,
                 tracking=int(1.2 * u))

    geo = {"tiles": tiles, "sub": sub_box, "bell": bell_box}
    return card, geo, (cw, ch), radius


def render_outro(out_mp4, w, h, fps, title="", pillar="cosmos", duration=None):
    portrait, u, cw, ch = _outro_layout(w, h)
    dur = float(duration or (3.8 if portrait else 5.2))
    accent = PILLAR_COLOR.get(pillar, BLUE)
    bg = _background(w, h)
    card, geo, (cw, ch), radius = _outro_card(w, h, title, pillar, accent)
    shadow = _shadow(cw, ch, radius, int(26 * u))
    cx, cy = (w - cw) // 2, (h - ch) // 2

    click_fracs = (0.20, 0.38, 0.56)
    click_times = [dur * f for f in click_fracs]
    sub_t = dur * 0.72
    bell_t = dur * 0.82
    exit_t = dur * 0.86

    sub_box = geo["sub"]
    bell_box = geo["bell"]
    sub_c = ((sub_box[0] + sub_box[2]) / 2, (sub_box[1] + sub_box[3]) / 2)
    bell_c = ((bell_box[0] + bell_box[2]) / 2, (bell_box[1] + bell_box[3]) / 2)
    tile_c = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in geo["tiles"]]
    start_pt = (w - int(60 * u), h - int(60 * u))
    end_pt = (w - int(30 * u), h + int(40 * u))
    f_sub = font(int(19 * u) if not portrait else int(21 * u), True)
    f_tile = font(int(17 * u), True)
    tile_icons = (_icon_heart, _icon_comment, _icon_share)
    tile_labels = ("LIKE", "COMMENT", "SHARE")
    tile_colors = (RED, BLUE, VIOLET)

    def frame(t):
        frame_img = bg.copy()
        k = _ease_out(_seg(t, 0.0, 0.55))
        off = int((1 - k) * 46 * u)
        frame_img.alpha_composite(shadow, (cx - int(26 * u), cy + off - int(26 * u)))

        dyn = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        dd = ImageDraw.Draw(dyn)

        for i, box in enumerate(geo["tiles"]):
            x1, y1, x2, y2 = box
            active = t >= click_times[i]
            p = _ease_out(_seg(t, click_times[i], click_times[i] + 0.22)) if active else 0.0
            base = (255, 255, 255, 255)
            dd.rounded_rectangle(box, radius=int(22 * u), fill=base,
                                 outline=_mix(LINE, tile_colors[i], p), width=2)
            if p > 0:
                dd.rounded_rectangle(box, radius=int(22 * u),
                                     fill=tile_colors[i] + (int(255 * p),))
            icon_col = _mix(tile_colors[i], (255, 255, 255), p)
            if portrait:
                icon_cx = x1 + int(52 * u)
                icon_cy = (y1 + y2) / 2
                tile_icons[i](dd, icon_cx, icon_cy, int(34 * u), icon_col)
                dd.text((x1 + int(96 * u), icon_cy - int(11 * u)), tile_labels[i],
                        font=font(int(21 * u), True),
                        fill=_mix(INK_SOFT, (255, 255, 255), p), anchor="lm")
                dd.text((x1 + int(96 * u), icon_cy + int(14 * u)),
                        ("Show some love", "Join the conversation", "Send it on")[i],
                        font=font(int(14 * u)),
                        fill=_mix(MUTED, (255, 255, 255), p), anchor="lm")
                if p > 0:
                    bx, by = x2 - int(32 * u), icon_cy
                    dd.ellipse([bx - int(11 * u), by - int(11 * u),
                                bx + int(11 * u), by + int(11 * u)],
                               fill=(255, 255, 255, int(255 * p)))
                    _icon_check(dd, bx, by, int(12 * u), tile_colors[i] + (int(255 * p),),
                                width=max(2, int(2 * u)))
                else:
                    _icon_arrow(dd, x2 - int(38 * u), icon_cy, int(17 * u), MUTED_LIGHT)
            else:
                icon_s = int(40 * u)
                icon_y = y1 + (y2 - y1) * 0.38
                tile_icons[i](dd, (x1 + x2) / 2, icon_y, icon_s, icon_col)
                dd.text(((x1 + x2) / 2, y2 - int(34 * u)), tile_labels[i], font=f_tile,
                        fill=_mix(INK_SOFT, (255, 255, 255), p), anchor="mm")
                if p > 0:
                    bx, by = x2 - int(18 * u), y1 + int(18 * u)
                    dd.ellipse([bx - int(10 * u), by - int(10 * u),
                                bx + int(10 * u), by + int(10 * u)],
                               fill=(255, 255, 255, int(255 * p)))
                    _icon_check(dd, bx, by, int(11 * u), tile_colors[i] + (int(255 * p),),
                                width=max(2, int(2 * u)))

        subscribed = t >= sub_t
        pop = 0.94 + 0.06 * _ease_out(_seg(t, sub_t, sub_t + 0.22)) if subscribed else 1.0
        _sub_button(dd, sub_box, subscribed, f_sub, accent, scale=pop)
        shake = 0.0
        if bell_t <= t <= bell_t + 0.55:
            rt = (t - bell_t) / 0.55
            shake = math.sin(rt * 34) * 5 * u * (1 - rt)
        _bell_button(dd, bell_box, t >= bell_t, f_sub, accent, shake=shake)

        if sub_t + 0.10 <= t <= sub_t + 1.0:
            rt = _seg(t, sub_t + 0.10, sub_t + 1.0)
            bx = sub_box[2] - int(24 * u)
            by = sub_box[1] - int(8 * u) - int(32 * u) * _ease_out(rt)
            alpha = int(255 * (1 - _ease_out(rt)))
            bw, bh = int(52 * u), int(27 * u)
            dd.rounded_rectangle([bx - bw / 2, by - bh / 2, bx + bw / 2, by + bh / 2],
                                 radius=bh / 2, fill=RED + (alpha,))
            dd.text((bx, by + 1), "+1", font=font(int(13 * u), True),
                    fill=(255, 255, 255, alpha), anchor="mm")

        card_frame = card.copy()
        card_frame.alpha_composite(dyn)
        if k < 1:
            a = card_frame.getchannel("A").point(lambda v: int(v * k))
            card_frame.putalpha(a)
        frame_img.alpha_composite(card_frame, (cx, cy + off))

        # cursor path
        if t >= 0.30:
            alpha = _ease_out(_seg(t, 0.30, 0.55))
            pts = [start_pt] + [(cx + p[0], cy + p[1]) for p in tile_c] + \
                  [(cx + sub_c[0], cy + sub_c[1]), (cx + bell_c[0], cy + bell_c[1])]
            times = [0.0, click_times[0] - 0.12, click_times[1] - 0.12,
                     click_times[2] - 0.12, sub_t - 0.12, bell_t - 0.10]
            if t < times[1]:
                kk = _ease_io(_seg(t, 0.55, times[1]))
                px_, py_ = _lerp(pts[0][0], pts[1][0], kk), _lerp(pts[0][1], pts[1][1], kk)
            elif t < times[2]:
                kk = _ease_io(_seg(t, click_times[0], times[2]))
                px_, py_ = _lerp(pts[1][0], pts[2][0], kk), _lerp(pts[1][1], pts[2][1], kk)
            elif t < times[3]:
                kk = _ease_io(_seg(t, click_times[1], times[3]))
                px_, py_ = _lerp(pts[2][0], pts[3][0], kk), _lerp(pts[2][1], pts[3][1], kk)
            elif t < times[4]:
                kk = _ease_io(_seg(t, click_times[2], times[4]))
                px_, py_ = _lerp(pts[3][0], pts[4][0], kk), _lerp(pts[3][1], pts[4][1], kk)
            elif t < times[5]:
                kk = _ease_io(_seg(t, sub_t, times[5]))
                px_, py_ = _lerp(pts[4][0], pts[5][0], kk), _lerp(pts[4][1], pts[5][1], kk)
            elif t < exit_t:
                px_, py_ = pts[5]
            else:
                kk = _ease_io(_seg(t, exit_t, dur - 0.12))
                px_, py_ = _lerp(pts[5][0], end_pt[0], kk), _lerp(pts[5][1], end_pt[1], kk)
                alpha *= (1 - kk)
            _draw_cursor(frame_img, px_, py_, alpha)
            for i, ct in enumerate(click_times):
                _ripple(frame_img, cx + tile_c[i][0], cy + tile_c[i][1],
                        _seg(t, ct, ct + 0.38), tile_colors[i])
            _ripple(frame_img, cx + sub_c[0], cy + sub_c[1], _seg(t, sub_t, sub_t + 0.38))
            _ripple(frame_img, cx + bell_c[0], cy + bell_c[1], _seg(t, bell_t, bell_t + 0.38), accent)

        return frame_img

    return _encode_frames(Path(out_mp4), w, h, fps, int(round(dur * fps)), frame)


# ------------------------------------------------------------------ audio


def _synth_audio(out_mp3, duration: float, kind: str = "intro", click_at: float | None = None):
    if kind == "intro":
        freqs = ((220.0, 0.085), (277.18, 0.070), (329.63, 0.058))
    else:
        freqs = ((174.61, 0.085), (220.0, 0.070), (261.63, 0.058))
    cmd = [FFMPEG, "-y"]
    for f, _ in freqs:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={f}:duration={duration:.3f}:sample_rate=44100"]
    filt = []
    for i, (_, v) in enumerate(freqs):
        filt.append(f"[{i}:a]volume={v},aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
    mix = "".join(f"[a{i}]" for i in range(len(freqs)))
    inputs = len(freqs)
    if click_at is not None:
        cmd += ["-f", "lavfi", "-i",
                f"sine=frequency=1046.5:duration=0.14:sample_rate=44100"]
        filt.append(f"[{inputs}:a]volume=0.16,afade=t=out:st=0.02:d=0.12,"
                    f"adelay={int(click_at * 1000)}|{int(click_at * 1000)}[pop]")
        mix += "[pop]"
        inputs += 1
    fade_out = max(0.0, duration - 1.0)
    filt.append(f"{mix}amix=inputs={inputs}:normalize=0,"
                f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out:.3f}:d=1.0,"
                f"lowpass=f=1800,alimiter=limit=0.9[a]")
    cmd += ["-filter_complex", ";".join(filt), "-map", "[a]",
            "-c:a", "libmp3lame", "-q:a", "3", str(out_mp3)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def concat_audio(files, out_mp3):
    files = [str(f) for f in files if f and Path(f).exists()]
    if not files:
        raise ValueError("concat_audio: no input files")
    cmd = [FFMPEG, "-y"]
    for f in files:
        cmd += ["-i", f]
    n = len(files)
    parts = [f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]"
             for i in range(n)]
    parts.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[a]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[a]",
            "-c:a", "libmp3lame", "-q:a", "3", str(out_mp3)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return Path(out_mp3)


def shift_srt(src, dst, offset: float):
    ts_re = re.compile(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})")

    def repl(m):
        h, mi, s, ms = (int(g) for g in m.groups())
        total = h * 3600 + mi * 60 + s + ms / 1000.0 + offset
        total = max(0.0, total)
        hh = int(total // 3600)
        mm = int((total % 3600) // 60)
        ss = int(total % 60)
        mmm = int(round((total - int(total)) * 1000))
        if mmm >= 1000:
            ss += 1
            mmm -= 1000
        return f"{hh:02d}:{mm:02d}:{ss:02d},{mmm:03d}"

    text = Path(src).read_text(encoding="utf-8", errors="replace")
    Path(dst).write_text(ts_re.sub(repl, text), encoding="utf-8")
    return Path(dst)


# ------------------------------------------------------------------ video helpers


def concat_videos(files, out_mp4, fps, preset="fast", crf="20"):
    files = [Path(f) for f in files]
    lst = Path(out_mp4).with_suffix(".concat.txt")
    lst.write_text("\n".join(f"file '{f.as_posix()}'" for f in files), encoding="utf-8")
    copy_cmd = [FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                "-c", "copy", str(out_mp4)]
    r = subprocess.run(copy_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode == 0 and Path(out_mp4).exists() and Path(out_mp4).stat().st_size > 1024:
        return Path(out_mp4)
    subprocess.run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                    "-pix_fmt", "yuv420p", "-r", str(fps), str(out_mp4)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return Path(out_mp4)


def overlay_cards(video_in, video_out, cards, fps, preset="fast", crf="20"):
    if not cards:
        shutil.copyfile(video_in, video_out)
        return Path(video_out)
    dur = _probe_duration(video_in)
    cmd = [FFMPEG, "-y", "-i", str(video_in)]
    for c in cards:
        cmd += ["-framerate", str(fps), "-loop", "1", "-t", f"{dur:.3f}", "-i", str(c["png"])]
    parts, prev = [], "0:v"
    for i, c in enumerate(cards, start=1):
        st = max(0.0, float(c["start"]))
        en = min(dur, st + float(c["dur"]))
        fd = min(0.45, max(0.12, (en - st) / 4))
        parts.append(f"[{i}:v]format=rgba,"
                     f"fade=t=in:st={st:.3f}:d={fd:.3f}:alpha=1,"
                     f"fade=t=out:st={max(st, en - fd):.3f}:d={fd:.3f}:alpha=1[c{i}]")
        parts.append(f"[{prev}][c{i}]overlay=0:0:format=auto[v{i}]")
        prev = f"v{i}"
    cmd += ["-filter_complex", ";".join(parts), "-map", f"[{prev}]", "-an",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-r", str(fps), str(video_out)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return Path(video_out)


# ------------------------------------------------------------------ motion cards

_NUM_RE = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*"
    r"(billion|million|trillion|thousand|percent|%|light[- ]years?|years?|km|"
    r"kilometres?|kilometers?|miles?|metres?|meters?|seconds?|minutes?|hours?|"
    r"days?|degrees?)?",
    re.I,
)


def _clean_sentence(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip("\"'“”‘’ ")
    return s


def _truncate_words(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" ,.;:-") + "…"


def _sentences(narration: str) -> list[str]:
    text = re.sub(r"\s+", " ", narration or "").strip()
    if not text:
        return []
    parts = re.split(r"(?<=[.!?])\s+", text)
    return [p.strip() for p in parts if len(p.split()) >= 4]


def _pick_stat(sentences, used):
    best = None
    for idx, s in enumerate(sentences):
        if idx in used:
            continue
        for m in _NUM_RE.finditer(s):
            num, unit = m.group(1).rstrip(".,"), (m.group(2) or "")
            digits = re.sub(r"[^\d]", "", num)
            if len(digits) < 2 and not unit:
                continue
            big = f"{num} {unit}".strip()
            if len(big) > 18:
                big = num
            # keep the whole sentence: cutting the number out breaks grammar
            label = _truncate_words(_clean_sentence(s), 96)
            score = len(digits) + (6 if unit else 0)
            if "." in num:
                score += 2
            # a bare year makes a weak "by the numbers" card
            if not unit and len(digits) == 4 and 1000 <= int(digits) <= 2100:
                continue
            if not unit and len(digits) == 1:
                score -= 4
            if best is None or score > best[0]:
                best = (score, idx, big, label)
    if best is None:
        return None
    return {"kind": "stat", "big": best[2], "label": best[3], "_idx": best[1]}


def _pick_quote(sentences, used):
    candidates = []
    for idx, s in enumerate(sentences):
        if idx in used:
            continue
        words = len(s.split())
        if 7 <= words <= 24:
            candidates.append((abs(words - 13), idx, s))
    if not candidates:
        return None
    candidates.sort()
    _, idx, s = candidates[0]
    return {"kind": "quote", "text": _truncate_words(_clean_sentence(s), 110), "_idx": idx}


def plan_cards(narration, title, pillar, video_dur, offset=0.0, short=False):
    """Pick 2-3 typography cards and place them across the body of the video."""
    sents = _sentences(narration)
    if not sents:
        return []
    used: set[int] = set()
    specs = []
    want = 2 if short else 3
    pickers = (_pick_stat, _pick_quote, _pick_stat, _pick_quote, _pick_quote)
    for picker in pickers:
        if len(specs) >= want:
            break
        item = picker(sents, used)
        if item:
            used.add(item["_idx"])
            specs.append(item)

    if not short:
        fracs = (0.16, 0.42, 0.68)
        card_dur = min(5.0, max(3.6, video_dur * 0.07))
    else:
        fracs = (0.20, 0.58)
        card_dur = min(3.0, max(2.2, video_dur * 0.09))

    if not specs:
        return []
    fracs = fracs[:len(specs)]
    out = []
    for spec, frac in zip(specs, fracs):
        start = offset + video_dur * frac
        if start + card_dur > offset + video_dur - 1.2:
            start = max(offset + 1.0, offset + video_dur - card_dur - 1.2)
        spec = dict(spec)
        spec.pop("_idx", None)
        spec["start"] = start
        spec["dur"] = card_dur
        out.append(spec)
    return out


def _render_card_png(path, spec, w, h, pillar):
    portrait = h > w
    u = min(w, h) / 1080.0
    accent = PILLAR_COLOR.get(pillar, BLUE)
    label = PILLAR_LABEL.get(pillar, "COSMOS")
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    pw = (w - int(100 * u)) if portrait else min(int(1180 * u), w - int(160 * u))
    pad = int(34 * u)
    inner_w = pw - pad * 2 - int(30 * u)

    # measure the content first so the panel hugs the text instead of leaving
    # a big empty block under a one-line quote
    if spec["kind"] == "stat":
        ph = int(250 * u)
        tf = tlines = None
    else:
        tf, tlines = _fit_text(d, spec.get("text", ""), inner_w - int(24 * u),
                               3, int(33 * u), int(21 * u), bold=False)
        line_h = int(tf.size * 1.28)
        ph = max(int(180 * u), int(120 * u) + line_h * len(tlines))

    if portrait:
        px = int(50 * u)
        py = int(300 * u)
    else:
        # keep the card clear of the burned-in subtitles at the bottom
        px = int(80 * u)
        py = int(140 * u)

    # shadow + panel
    sh = Image.new("RGBA", (pw + 60, ph + 60), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([30, 34, 30 + pw, 34 + ph], radius=int(26 * u),
                                         fill=(2, 6, 23, 90))
    sh = sh.filter(ImageFilter.GaussianBlur(int(18 * u)))
    img.alpha_composite(sh, (px - 30, py - 30))

    d.rounded_rectangle([px, py, px + pw, py + ph], radius=int(26 * u),
                        fill=(11, 18, 32, 240), outline=accent + (150,), width=2)
    d.rounded_rectangle([px, py + int(22 * u), px + int(8 * u), py + ph - int(22 * u)],
                        radius=int(4 * u), fill=accent)

    x = px + pad + int(14 * u)

    # pillar pill top-right
    pf = font(int(12 * u), True)
    ptw = _text_w(d, label, pf)
    pbox = (px + pw - pad - ptw - int(26 * u), py + int(20 * u),
            px + pw - pad, py + int(44 * u))
    _pill(d, pbox, label, pf, accent, (255, 255, 255, 18), outline=accent + (90,))

    if spec["kind"] == "stat":
        _tracked(d, (x, py + int(22 * u)), "BY THE NUMBERS", font(int(12 * u), True),
                 accent, tracking=int(2 * u))
        big = spec.get("big", "")
        bf, blines = _fit_text(d, big, inner_w, 1, int(86 * u), int(46 * u), bold=True)
        d.text((x, py + int(52 * u)), blines[0] if blines else big, font=bf,
               fill=(255, 255, 255))
        lf, llines = _fit_text(d, spec.get("label", ""), inner_w,
                               2, int(25 * u), int(17 * u), bold=False)
        ly = py + ph - int(30 * u) - int(lf.size * 1.28) * len(llines)
        for i, line in enumerate(llines):
            d.text((x, ly + i * int(lf.size * 1.28)), line, font=lf, fill=(203, 213, 225))
    else:
        _tracked(d, (x, py + int(22 * u)), "FROM THE SCRIPT", font(int(12 * u), True),
                 accent, tracking=int(2 * u))
        qf = font(int(64 * u), True)
        d.text((x - int(4 * u), py + int(34 * u)), "“", font=qf, fill=accent + (170,))
        ty = py + int(78 * u)
        for i, line in enumerate(tlines):
            d.text((x + int(40 * u), ty + i * int(tf.size * 1.28)), line, font=tf,
                   fill=(241, 245, 249))

    img.save(path, "PNG")
    return Path(path)


def render_cards(specs, workdir, w, h, pillar):
    out = []
    for i, spec in enumerate(specs):
        p = Path(workdir) / f"motion_card_{i}.png"
        _render_card_png(p, spec, w, h, pillar)
        item = dict(spec)
        item["png"] = p
        out.append(item)
    return out


# ------------------------------------------------------------------ branding


def build_branding(workdir, w, h, fps, title, pillar="cosmos"):
    """Render intro + outro video/audio and return everything the pipeline needs."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    portrait = h > w
    i_dur = 3.4 if portrait else 5.4
    o_dur = 3.8 if portrait else 5.2
    intro_v = workdir / "brand_intro.mp4"
    outro_v = workdir / "brand_outro.mp4"
    render_intro(intro_v, w, h, fps, title, pillar, i_dur)
    render_outro(outro_v, w, h, fps, title, pillar, o_dur)
    intro_a = workdir / "brand_intro.mp3"
    outro_a = workdir / "brand_outro.mp3"
    _synth_audio(intro_a, i_dur, "intro", click_at=i_dur * 0.46)
    _synth_audio(outro_a, o_dur, "outro", click_at=o_dur * 0.72)
    return {
        "intro_video": intro_v,
        "outro_video": outro_v,
        "intro_audio": intro_a,
        "outro_audio": outro_a,
        "intro_dur": i_dur,
        "outro_dur": o_dur,
    }


# ------------------------------------------------------------------ CLI


def _contact_sheet(folder, out_jpg, cols=4, thumb_h=300):
    files = sorted(Path(folder).glob("*.png"))
    if not files:
        return None
    first = Image.open(files[0])
    tw = max(1, int(first.width * thumb_h / first.height))
    thumbs = [Image.open(f).convert("RGB").resize((tw, thumb_h)) for f in files]
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, rows * thumb_h), (255, 255, 255))
    for i, t in enumerate(thumbs):
        sheet.paste(t, ((i % cols) * tw, (i // cols) * thumb_h))
    sheet.save(out_jpg, quality=88)
    return out_jpg


def _test():
    base = Path(__file__).resolve().parent / "work" / "motion_test"
    base.mkdir(parents=True, exist_ok=True)
    title = "Dark Oxygen: Life Without Sunlight Changes Everything"
    for name, w, h, fps in (("long", 1920, 1080, 25), ("short", 1080, 1920, 30)):
        print("rendering", name, "...")
        i = base / f"intro_{name}.mp4"
        o = base / f"outro_{name}.mp4"
        d1 = render_intro(i, w, h, fps, title, "biology")
        d2 = render_outro(o, w, h, fps, title, "biology")
        print(f"  intro {d1:.1f}s  outro {d2:.1f}s")
        for vid, tag in ((i, "intro"), (o, "outro")):
            frames = base / f"frames_{name}_{tag}"
            frames.mkdir(exist_ok=True)
            for f in frames.glob("*.png"):
                f.unlink()
            subprocess.run([FFMPEG, "-y", "-i", str(vid), "-vf", "fps=2,scale=360:-1",
                            str(frames / "%03d.png")],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            sheet = base / f"sheet_{name}_{tag}.jpg"
            _contact_sheet(frames, sheet, cols=4)
            print("  sheet:", sheet)
    print("done ->", base)


if __name__ == "__main__":
    if "--test" in sys.argv:
        _test()
    else:
        print(__doc__)
