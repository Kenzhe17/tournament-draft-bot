"""ELO Emoji V2 — 41 PNG, единая типографика.

Знак (+/−) рисуется вектором с толщиной штриха, измеренной по
цифре «0», и высотой = ink-высоте цифр. Цифры — Segoe UI Bold,
все глифы нормализованы к единому ink-размеру и общей базовой
линии. Canvas: высота 128, ширина динамическая (max 256).
"""
from PIL import Image, ImageDraw, ImageFont
import os

OUT = r"C:\rz3test\release-wt\assets\emoji\elo_v2"
FONT_PATH = r"C:\Windows\Fonts\segoeuib.ttf"
GREEN = (38, 215, 75, 255)
RED = (239, 54, 58, 255)
SILVER = (186, 192, 200, 255)
TARGET_H = 64      # ink-высота цифр
CANVAS_H = 128
PAD_X = 16
GAP_RATIO = 0.22   # зазор знак↔число как доля высоты цифр

def _font(size):
    return ImageFont.truetype(FONT_PATH, size)

def _render_text(text, size):
    """Рендер строки → (RGBA crop, ink_w, ink_h)."""
    font = _font(size)
    tmp = Image.new("RGBA", (600, 600))
    d = ImageDraw.Draw(tmp)
    d.text((300, 300), text, font=font, fill=(255, 255, 255, 255), anchor="mm")
    bbox = tmp.getchannel("A").getbbox()
    return tmp.crop(bbox), bbox[2]-bbox[0], bbox[3]-bbox[1]

def _fit_size(text):
    """Подобрать размер шрифта: ink-высота текста ≈ TARGET_H."""
    size = 100
    while True:
        _, _, h = _render_text(text, size)
        if h >= TARGET_H:
            break
        size += 2
    # Точная нормализация: рендер + resize до TARGET_H по высоте.
    img, w, h = _render_text(text, size)
    nw = max(1, round(w * TARGET_H / h))
    return img.resize((nw, TARGET_H), Image.LANCZOS)

def _stroke_width():
    """Толщина штриха по стенке цифры «0» на середине высоты."""
    img = _fit_size("0")
    a = img.getchannel("A")
    w, h = img.size
    y = h // 2
    runs, x = [], 0
    px = a.load()
    while x < w:
        if px[x, y] > 40:
            x0 = x
            while x < w and px[x, y] > 40:
                x += 1
            runs.append(x - x0)
        else:
            x += 1
    # runs: [левая стенка, правая стенка]
    return max(1, round(min(runs[:2]) if len(runs) >= 2 else runs[0]))

def _sign_layer(kind, h, stroke):
    """Слой знака: '+' — вертикальный+горизонтальный штрих высотой h;
    '−' — горизонтальная черта. Возвращает (RGBA, w, h)."""
    if kind == "plus":
        w = h
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        arm = stroke
        # вертикальный штрих
        x0 = (w - arm) // 2
        d.rounded_rectangle([x0, 0, x0 + arm, h], radius=arm // 2,
                            fill=(255, 255, 255, 255))
        # горизонтальный штрих
        y0 = (h - arm) // 2
        d.rounded_rectangle([0, y0, w, y0 + arm], radius=arm // 2,
                            fill=(255, 255, 255, 255))
    else:  # minus
        w = max(2 * stroke, round(h * 0.52))
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        y0 = (h - stroke) // 2
        d.rounded_rectangle([0, y0, w, y0 + stroke],
                            radius=stroke // 2,
                            fill=(255, 255, 255, 255))
    return img, w, h

def render_emoji(sign_kind, digits, color, path):
    num_img = _fit_size(digits)          # высота == TARGET_H
    nw, nh = num_img.size
    stroke = _stroke_width()
    if sign_kind:
        sign_img, sw, sh = _sign_layer(sign_kind, nh, stroke)
        gap = max(4, round(nh * GAP_RATIO))
    else:
        sw = gap = 0
    total_w = sw + gap + nw
    cw = max(CANVAS_H, total_w + 2 * PAD_X)
    canvas = Image.new("RGBA", (cw, CANVAS_H), (0, 0, 0, 0))
    # общий «бэнд» высотой nh по центру canvas — базовая линия общая
    y0 = (CANVAS_H - nh) // 2
    x = (cw - total_w) // 2
    num_col = Image.new("RGBA", num_img.size, color)
    num_col.putalpha(num_img.getchannel("A"))
    if sign_kind:
        sign_col = Image.new("RGBA", sign_img.size, color)
        sign_col.putalpha(sign_img.getchannel("A"))
        canvas.alpha_composite(sign_col, (x, y0))
    canvas.alpha_composite(num_col, (x + sw + gap, y0))
    canvas.save(path)
    return cw, total_w, stroke

def main():
    os.makedirs(OUT, exist_ok=True)
    stroke = _stroke_width()
    print("stroke =", stroke)
    manifest = []
    for i in range(1, 21):
        for kind, digits, color, tag in (
                ("plus", str(i), GREEN, "plus"),
                ("minus", str(i), RED, "minus")):
            fn = f"elo_{tag}_{i:02d}.png"
            cw, tw, _ = render_emoji(kind, digits, color,
                                     os.path.join(OUT, fn))
            manifest.append((fn, cw, tw))
    cw, tw, _ = render_emoji(None, "0", SILVER,
                             os.path.join(OUT, "elo_zero.png"))
    manifest.append(("elo_zero.png", cw, tw))
    for m in manifest:
        print(m)
    print("total", len(manifest))

if __name__ == "__main__":
    main()
