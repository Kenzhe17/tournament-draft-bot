"""Генерация PNG-ассетов для шести шаблонов Rich Presence (1024x1024 / 256x256)."""

from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent.parent / "web" / "assets"

# (top, bottom) цвета фона и акцент мотива
SPECS = {
    "closer":    {"bg": ("#241d2e", "#171320"), "fg": (196, 140, 220), "motif": "heart"},
    "midnight":  {"bg": ("#1c2331", "#12161f"), "fg": (143, 163, 191), "motif": "moon"},
    "ownpeople": {"bg": ("#1e2a24", "#141f1a"), "fg": (168, 198, 162), "motif": "people"},
    "together":  {"bg": ("#2b1f24", "#1c151a"), "fg": (216, 167, 177), "motif": "hearts"},
    "calm":      {"bg": ("#232428", "#17181c"), "fg": (201, 206, 214), "motif": "spark"},
    "ingame":    {"bg": ("#2b241b", "#1d1812"), "fg": (217, 185, 140), "motif": "gamepad"},
}


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def gradient(size: int, top: str, bottom: str) -> Image.Image:
    img = Image.new("RGB", (size, size))
    px = img.load()
    c1, c2 = hex_to_rgb(top), hex_to_rgb(bottom)
    for y in range(size):
        t = y / max(size - 1, 1)
        row = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
        for x in range(size):
            px[x, y] = row
    return img


def vignette(img: Image.Image, strength: float = 0.35) -> Image.Image:
    size = img.size[0]
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    d.ellipse((-size * 0.25, -size * 0.25, size * 1.25, size * 1.25), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(size * 0.18))
    black = Image.new("RGB", (size, size), (8, 8, 10))
    return Image.composite(img, black, mask.point(lambda v: int(v * (1 - strength) + v * strength)))


def heart_pts(cx: float, cy: float, s: float) -> list[tuple[float, float]]:
    """Контур сердца параметрически."""
    pts = []
    for i in range(120):
        t = i / 120 * 2 * math.pi
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((cx + x * s, cy - y * s))
    return pts


def draw_heart(d: ImageDraw.ImageDraw, cx, cy, s, fill, outline=None, width=0):
    pts = heart_pts(cx, cy, s)
    d.polygon(pts, fill=fill)
    if outline and width:
        d.line(pts + [pts[0]], fill=outline, width=width, joint="curve")


def motif_heart(d, s, fg):
    # Геометрическое сердце: контур + заполнение + блик
    c = s / 2
    draw_heart(d, c, c * 0.92, s * 0.028, None)
    draw_heart(d, c, c * 0.92, s * 0.030, fg)
    draw_heart(d, c, c * 0.90, s * 0.020, tuple(min(255, int(v * 1.35)) for v in fg))
    # маленькое второе сердце
    draw_heart(d, c * 1.32, c * 1.28, s * 0.016, fg)


def motif_moon(d, s, fg):
    c = s / 2
    r = s * 0.30
    # полумесяц: два круга через маску
    mask = Image.new("L", (s, s), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((c - r, c - r, c + r, c + r), fill=255)
    md.ellipse((c - r * 0.45, c - r * 1.15, c + r * 1.75, c + r * 0.75), fill=0)
    moon = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    md2 = ImageDraw.Draw(moon)
    md2.ellipse((c - r, c - r, c + r, c + r), fill=fg)
    moon.putalpha(mask)
    # звёзды
    rnd = random.Random(7)
    for _ in range(28):
        x, y = rnd.uniform(0.08, 0.92) * s, rnd.uniform(0.08, 0.92) * s
        if (x - c) ** 2 + (y - c) ** 2 < (r * 1.4) ** 2:
            continue
        rr = rnd.uniform(s * 0.004, s * 0.012)
        a = rnd.randint(120, 230)
        d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=fg[:3] + (a,))
    return moon


def motif_people(d, s, fg):
    c = s / 2
    # три абстрактные фигуры-«лепестка», смыкающиеся в центр
    base = fg[:3]
    cols = [fg, tuple(int(v * 0.82) for v in base) + (255,), tuple(min(255, int(v * 1.15)) for v in base) + (255,)]
    for i, col in enumerate(cols):
        ang = -math.pi / 2 + i * (2 * math.pi / 3)
        x = c + math.cos(ang) * s * 0.20
        y = c + math.sin(ang) * s * 0.20
        r = s * 0.13
        # «лепесток»: два круга + соединение
        d.ellipse((x - r, y - r, x + r, y + r), fill=col)
    # центральное ядро
    r = s * 0.10
    d.ellipse((c - r, c - r, c + r, c + r), fill=tuple(min(255, int(v * 1.25)) for v in base) + (255,))


def motif_hearts(d, s, fg):
    c = s / 2
    # два переплетённых сердца
    draw_heart(d, c - s * 0.055, c * 0.98, s * 0.030, tuple(int(v * 0.75) for v in fg))
    draw_heart(d, c + s * 0.055, c * 0.98, s * 0.030, fg)
    # блик-переплетение
    d.line([(c - s * 0.10, c * 0.75), (c + s * 0.10, c * 1.15)], fill=fg[:3] + (90,), width=max(2, s // 160))


def motif_spark(d, s, fg):
    c = s / 2
    # световой разлом: лучи из центра
    rnd = random.Random(11)
    for i in range(16):
        ang = i * math.pi / 8 + rnd.uniform(-0.05, 0.05)
        length = s * rnd.uniform(0.18, 0.34)
        w = s * rnd.uniform(0.006, 0.016)
        x1, y1 = c + math.cos(ang) * s * 0.05, c + math.sin(ang) * s * 0.05
        x2, y2 = c + math.cos(ang) * length, c + math.sin(ang) * length
        d.line([(x1, y1), (x2, y2)], fill=fg[:3] + (rnd.randint(90, 200),), width=max(2, int(w)))
    # ядро-искра
    r = s * 0.07
    for rr, al in ((r * 1.8, 60), (r, 255)):
        d.ellipse((c - rr, c - rr, c + rr, c + rr), fill=fg[:3] + (al,))


def motif_gamepad(d, s, fg):
    c = s / 2
    # стилизованный геймпад
    w, h = s * 0.62, s * 0.40
    x0, y0 = c - w / 2, c - h / 2
    d.rounded_rectangle((x0, y0, x0 + w, y0 + h), radius=h * 0.45, fill=fg)
    # «горб» сверху
    d.rounded_rectangle((c - w * 0.18, y0 - h * 0.18, c + w * 0.18, y0 + h * 0.1), radius=h * 0.12, fill=fg)
    dark = tuple(int(v * 0.35) for v in fg[:3]) + (255,)
    # d-pad
    d.rectangle((x0 + w * 0.14, y0 + h * 0.36, x0 + w * 0.14 + w * 0.05, y0 + h * 0.64), fill=dark)
    d.rectangle((x0 + w * 0.10, y0 + h * 0.44, x0 + w * 0.24, y0 + h * 0.56), fill=dark)
    # кнопки
    for i, (bx, by) in enumerate([(0.72, 0.38), (0.80, 0.46), (0.76, 0.54)]):
        r = s * 0.022
        col = dark if i == 1 else tuple(min(255, int(v * 1.2)) for v in fg[:3]) + (255,)
        d.ellipse((x0 + w * bx - r, y0 + h * by - r, x0 + w * bx + r, y0 + h * by + r), fill=col)


MOTIFS = {
    "heart": motif_heart,
    "moon": motif_moon,
    "people": motif_people,
    "hearts": motif_hearts,
    "spark": motif_spark,
    "gamepad": motif_gamepad,
}


def render(size: int, spec: dict, motif_name: str) -> Image.Image:
    img = gradient(size, spec["bg"][0], spec["bg"][1]).convert("RGBA")
    # мягкое свечение за мотивом
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    r = size * 0.42
    c = size / 2
    gd.ellipse((c - r, c - r, c + r, c + r), fill=spec["fg"] + (36,))
    glow = glow.filter(ImageFilter.GaussianBlur(size * 0.12))
    img = Image.alpha_composite(img, glow)
    d = ImageDraw.Draw(img)
    fg = spec["fg"] + (255,)
    if motif_name == "moon":
        moon = motif_moon(d, size, fg)
        img = Image.alpha_composite(img, moon)
    else:
        MOTIFS[motif_name](d, size, fg)
    # зернистость/виньетка
    img = vignette(img.convert("RGB"), 0.22)
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for tid, spec in SPECS.items():
        motif = spec["motif"]
        large = render(1024, spec, motif)
        small = render(256, spec, motif)
        large.save(OUT / f"{tid}_large.png", optimize=True)
        small.save(OUT / f"{tid}_small.png", optimize=True)
        print(f"{tid}: ok")


if __name__ == "__main__":
    main()
