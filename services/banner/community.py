"""Community-баннер r!z3 — «r!z3 / more than a game» (Session 18).

Упрощённый автоматический Server Banner: стилизованный визуальный
элемент сообщества вместо статистической панели. Минимум текста:
логотип, слоган и один реальный показатель (численность сервера).

- Soft Dark Social палитра — только токены utils/design/colors.py,
  без хардкода цветов;
- фон — заменяемый asset (background_path / env BANNER_COMMUNITY_BG,
  по умолчанию assets_ds_server/server_banner/community_bg.png);
  кэш фона ключируется по пути;
- рендер идёт через _png_run_native — тот же admission-control и
  ThreadPoolExecutor, что и классический баннер (rate limits,
  RSS-метрики, load-shedding сохраняются);
- синтетический preview: render_synthetic_banner_png() — без guild/DB.
"""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from services.banner.renderer import (
    _draw_banner_text, _fit_text, _pil_font, _png_run_native,
)
from utils.design import colors
from utils.design.formatters import plural

logger = logging.getLogger(__name__)

ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets_ds_server"
DEFAULT_BG_PATH = (
    ASSETS_DIR / "server_banner" / "community_bg.png"
)

# Canvas совпадает с классическим баннером — единый pipeline
# guild.edit(banner=...) и Discord-совместимые размеры.
VW, VH = 1672, 941

# Layout: композиция по центру с мягким смещением влево.
TITLE_X, TITLE_TOP = 220, 330
TITLE_FONT = 170
TAGLINE_X, TAGLINE_TOP, TAGLINE_FONT = 232, 560, 52
METRIC_X, METRIC_TOP, METRIC_FONT = 236, 680, 40
ACCENT_X, ACCENT_Y, ACCENT_W, ACCENT_H = 236, 250, 120, 10

TAGLINE = "more than a game"

_bg_cache: dict[str, Image.Image] = {}


def _rgb(color_int: int) -> tuple[int, int, int]:
    return ((color_int >> 16) & 255, (color_int >> 8) & 255,
            color_int & 255)


def resolve_background_path(background: str | Path | None = None) -> Path:
    """Фон баннера: явный параметр → env → default asset."""
    if background:
        return Path(background)
    env = os.environ.get("BANNER_COMMUNITY_BG", "").strip()
    if env:
        return Path(env)
    return DEFAULT_BG_PATH


def _load_background(path: Path) -> Image.Image | None:
    """Кэшированный фон по пути; None — генерируем gradient."""
    key = str(path)
    if key in _bg_cache:
        return _bg_cache[key]
    img = None
    try:
        if path.exists():
            img = Image.open(path).convert("RGBA")
            if img.size != (VW, VH):
                img = img.resize((VW, VH), Image.LANCZOS)
    except Exception as exc:  # noqa: BLE001
        logger.warning("community banner bg load failed %s: %s",
                       path, exc)
        img = None
    _bg_cache[key] = img  # type: ignore[assignment]
    return img


def _fallback_background() -> Image.Image:
    """Synthetic dark gradient — Soft Dark Social, если asset нет."""
    top = _rgb(colors.NIGHT) + (255,)
    bottom = (18, 16, 24, 255)
    img = Image.new("RGBA", (VW, VH))
    px = img.load()
    for y in range(VH):
        t = y / VH
        col = tuple(int(top[i] * (1 - t) + bottom[i] * t)
                    for i in range(4))
        for x in range(0, VW, 4):
            px[x, y] = col
    # Мягкие glow-пятна в акцентных тонах.
    glow = Image.new("RGBA", (VW, VH), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for cx, cy, r, col in (
        (1350, 260, 420, _rgb(colors.SIGNATURE) + (38,)),
        (1420, 760, 480, _rgb(colors.BLUSH) + (30,)),
    ):
        gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=col)
    glow = glow.filter(ImageFilter.GaussianBlur(120))
    img = Image.alpha_composite(img, glow)
    return img


def _metric_text(member_count: int | None,
                 online_count: int | None) -> str | None:
    """Один маленький реальный показатель — без ложных нулей."""
    if member_count and member_count > 0:
        return f"{member_count} {plural(member_count, 'участник', 'участника', 'участников')}"
    if online_count and online_count > 0:
        return f"{online_count} в сети"
    return None


def _render_community_native(
    *,
    member_count: int | None = None,
    online_count: int | None = None,
    background: str | Path | None = None,
) -> bytes:
    """Синхронный Pillow-рендер community-баннера → PNG bytes."""
    path = resolve_background_path(background)
    img = _load_background(path)
    if img is None:
        img = _fallback_background()
    else:
        img = img.copy()

    pearl = _rgb(colors.PEARL) + (255,)
    mist = _rgb(colors.MIST) + (255,)
    champagne = _rgb(colors.CHAMPAGNE) + (255,)

    # Акцентная полоса.
    d = ImageDraw.Draw(img)
    d.rectangle(
        (ACCENT_X, ACCENT_Y, ACCENT_X + ACCENT_W, ACCENT_Y + ACCENT_H),
        fill=_rgb(colors.SIGNATURE) + (230,))

    _draw_banner_text(
        img, x=TITLE_X, top=TITLE_TOP, text="r!z3",
        size=TITLE_FONT, weight=800, fill=pearl, ls=4.0,
        line_height=1.0, shadow=(0, 4, 18, 0.55))
    _draw_banner_text(
        img, x=TAGLINE_X, top=TAGLINE_TOP, text=TAGLINE,
        size=TAGLINE_FONT, weight=600, fill=mist, ls=2.0,
        shadow=(0, 2, 10, 0.5))

    metric = _metric_text(member_count, online_count)
    if metric:
        _draw_banner_text(
            img, x=METRIC_X, top=METRIC_TOP,
            text=f"✦ {metric}",
            size=METRIC_FONT, weight=600, fill=champagne, ls=1.5,
            shadow=(0, 2, 8, 0.5))

    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG")
    return out.getvalue()


async def render_community_banner_png(
    *,
    member_count: int | None = None,
    online_count: int | None = None,
    background: str | Path | None = None,
) -> bytes:
    """Async-обёртка community-рендера (admission control общий)."""
    return await _png_run_native(
        _render_community_native,
        member_count=member_count,
        online_count=online_count,
        background=background,
    )


def community_content_hash(
    *,
    member_count: int | None = None,
    online_count: int | None = None,
    background: str | Path | None = None,
) -> str:
    """Дешёвый fingerprint входных данных (без полного рендера).

    Используется для no-op проверки до рендера/публикации: если входы
    не изменились — Discord API не трогаем. Фон учитывается по
    mtime+size, чтобы замена asset'а инвалидировала кэш.
    """
    import hashlib

    path = resolve_background_path(background)
    try:
        st = path.stat()
        bg_part = f"{path.name}:{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        bg_part = f"{path.name}:missing"
    raw = f"community|{member_count}|{online_count}|{bg_part}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


async def render_synthetic_banner_png(
    *,
    member_count: int = 128,
    online_count: int | None = None,
    background: str | Path | None = None,
) -> bytes:
    """Synthetic preview без guild/DB — для /banner preview и tools."""
    return await render_community_banner_png(
        member_count=member_count,
        online_count=online_count,
        background=background,
    )
