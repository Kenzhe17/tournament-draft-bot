#!/usr/bin/env python3
"""Собрать outline_quiz под Foundation contract v1.

Источник: Natural Earth 1:50m admin-0 map units (public domain,
https://www.naturalearthdata.com). Детерминированно:
одинаковые GeoJSON-входы → одинаковые PNG/каталог/манифест.

Выход (contract layout):
- ``content/events/outline_quiz.json`` — CatalogSpec-bundled;
- ``content/events/media/outline_quiz/manifest.json`` +
  ``<sha256[:16]>.png`` — MediaSpec-bundled.

Использование:
    python tools/build_outline_quiz_assets.py \
        --geojson-dir C:/path/to/ne_50m
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import unicodedata
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageDraw, ImageFilter, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services import event_media  # noqa: E402

MAP_FILE = "ne_50m_admin_0_map_units.geojson"
OUT_CATALOG = ROOT / "content" / "events" / "outline_quiz.json"
OUT_MEDIA = ROOT / "content" / "events" / "media" / "outline_quiz"
CONTENT_VERSION = "ne-50m-5.1.1-mapunits-20250601"
GAME_ID = "outline_quiz"
FILL_RGBA = (88, 101, 242, 255)
CANVAS = 512
SUPERSAMPLE = 4
KM_PER_DEG = 111.195
MIN_AREA_KM2 = 40.0

# ------------------------------------------------------------- normalize


def _fold_char(ch: str) -> str:
    if ch.isascii():
        return ch
    name = unicodedata.name(ch, "")
    if name.startswith("CYRILLIC"):
        return ch
    dec = unicodedata.normalize("NFKD", ch)
    out = "".join(c for c in dec if not unicodedata.combining(c))
    return out if out.isascii() else ch


def _norm(text: Any) -> str:
    """Та же нормализация, что в services/event_types/outline_quiz."""
    t = unicodedata.normalize("NFC", str(text or ""))
    t = t.strip().lower().replace("ё", "е")
    out = []
    for ch in t:
        if ch.isalnum():
            out.append(_fold_char(ch))
        else:
            out.append(" ")
    return " ".join("".join(out).split())


# ------------------------------------------------------------- geometry


def iter_polygons(geom: dict[str, Any]) -> Iterable[dict[str, Any]]:
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        if coords:
            yield {"exterior": coords[0], "holes": coords[1:]}
    elif gtype == "MultiPolygon":
        for poly in coords:
            if poly:
                yield {"exterior": poly[0], "holes": poly[1:]}


def unwrap_ring(ring: Iterable[Iterable[float]]) -> list[tuple[float, float]]:
    pts = [(float(p[0]), float(p[1])) for p in ring]
    if not pts:
        return []
    out = [pts[0]]
    prev = pts[0][0]
    for lon, lat in pts[1:]:
        k = round((prev - lon) / 360.0)
        adj = lon + 360.0 * k
        out.append((adj, lat))
        prev = adj
    if len(out) > 1 and out[0][0] != out[-1][0]:
        k = round((out[-2][0] - out[-1][0]) / 360.0)
        out[-1] = (out[-1][0] + 360.0 * k, out[-1][1])
    return out


def _rep_lon(pts: list[tuple[float, float]]) -> float:
    sx = sy = 0.0
    for lon, _lat in pts:
        r = math.radians(lon)
        sx += math.sin(r)
        sy += math.cos(r)
    if abs(sx) < 1e-12 and abs(sy) < 1e-12:
        return sum(p[0] for p in pts) / len(pts)
    return math.degrees(math.atan2(sx, sy))


def collect_polygons(geoms: Iterable[dict[str, Any]]
                     ) -> list[dict[str, Any]]:
    polys: list[dict[str, Any]] = []
    for geom in geoms:
        for poly in iter_polygons(geom):
            ext = unwrap_ring(poly["exterior"])
            if len(ext) < 4:
                continue
            holes = [unwrap_ring(h) for h in poly["holes"]]
            holes = [h for h in holes if len(h) >= 4]
            polys.append({"exterior": ext, "holes": holes})
    if not polys:
        return []
    reps = [_rep_lon(p["exterior"]) for p in polys]
    sx = sum(math.sin(math.radians(r)) for r in reps)
    sy = sum(math.cos(math.radians(r)) for r in reps)
    center = math.degrees(math.atan2(sx, sy)) if (sx or sy) \
        else sum(reps) / len(reps)
    for poly, rep in zip(polys, reps):
        off = 360.0 * round((center - rep) / 360.0)
        poly["exterior"] = [(lon + off, lat) for lon, lat in
                            poly["exterior"]]
        poly["holes"] = [[(lon + off, lat) for lon, lat in h]
                         for h in poly["holes"]]
    return polys


def _ring_area(pts: list[tuple[float, float]]) -> float:
    a = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        a += x1 * y2 - x2 * y1
    return a / 2.0


def polygon_area_km2(poly: dict[str, Any]) -> float:
    ext = _ring_area(poly["exterior"])
    holes = sum(_ring_area(h) for h in poly["holes"])
    mean_lat = sum(lat for _lon, lat in poly["exterior"]) \
        / max(1, len(poly["exterior"]))
    cos_lat = max(0.05, abs(math.cos(math.radians(mean_lat))))
    return max(0.0, abs(ext) - abs(holes)) \
        * cos_lat * KM_PER_DEG * KM_PER_DEG


def geometry_stats(polys: list[dict[str, Any]]) -> dict[str, float | int]:
    if not polys:
        return {"area_km2": 0.0, "parts": 0,
                "lon_span": 0.0, "lat_span": 0.0}
    lons = [lon for p in polys for lon, _lat in p["exterior"]]
    lats = [lat for p in polys for _lon, lat in p["exterior"]]
    return {
        "area_km2": sum(polygon_area_km2(p) for p in polys),
        "parts": len(polys),
        "lon_span": max(lons) - min(lons),
        "lat_span": max(lats) - min(lats),
    }


def _project(polys: list[dict[str, Any]]) -> tuple[list[dict[str, Any]],
                                           float, float]:
    lats = [lat for p in polys for _lon, lat in p["exterior"]]
    mean_lat = sum(lats) / max(1, len(lats))
    cos_lat = max(0.05, math.cos(math.radians(mean_lat)))
    proj = []
    minx = miny = float("inf")
    maxx = maxy = float("-inf")
    for p in polys:
        ext = [(lon * cos_lat, lat) for lon, lat in p["exterior"]]
        holes = [[(lon * cos_lat, lat) for lon, lat in h]
                 for h in p["holes"]]
        for pts in [ext] + holes:
            for x, y in pts:
                minx, maxx = min(minx, x), max(maxx, x)
                miny, maxy = min(miny, y), max(maxy, y)
        proj.append({"exterior": ext, "holes": holes})
    return proj, minx, miny


def render_png(polys: list[dict[str, Any]], out_path: Path,
               size: int = CANVAS) -> None:
    if not polys:
        raise ValueError("empty geometry")
    ss = size * SUPERSAMPLE
    proj, minx, miny = _project(polys)
    maxx = max(x for p in proj for x, _y in p["exterior"])
    maxy = max(y for p in proj for _x, y in p["exterior"])
    pad = ss * 0.055
    avail = ss - 2 * pad
    span_x = max(1e-9, maxx - minx)
    span_y = max(1e-9, maxy - miny)
    scale = min(avail / span_x, avail / span_y)
    off_x = (ss - span_x * scale) / 2
    off_y = (ss - span_y * scale) / 2

    def px(pt: tuple[float, float]) -> tuple[float, float]:
        x, y = pt
        return (off_x + (x - minx) * scale,
                off_y + (maxy - y) * scale)

    mask = Image.new("L", (ss, ss), 0)
    md = ImageDraw.Draw(mask)
    for p in proj:
        md.polygon([px(pt) for pt in p["exterior"]], fill=255)
    for p in proj:
        for h in p["holes"]:
            md.polygon([px(pt) for pt in h], fill=0)
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)
    mask = mask.filter(ImageFilter.GaussianBlur(0.6))

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    solid = Image.new("RGBA", (size, size), FILL_RGBA)
    img.paste(solid, (0, 0), mask)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    info = PngImagePlugin.PngInfo()
    img.save(out_path, format="PNG", optimize=True, pnginfo=info)


def load_geojson(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------- catalog data

GEO_UNIT_COUNTRIES = {"GBR", "SRB", "PRT", "PNG", "GEO", "FRA", "BIH",
                      "BEL"}
CONTINENT_RU = {
    "Africa": "Африка", "Asia": "Азия", "Europe": "Европа",
    "North America": "Северная Америка",
    "South America": "Южная Америка", "Oceania": "Океания",
    "Antarctica": "Антарктида",
}
OVERRIDES = {
    "GBR": {"answer": "Великобритания", "name_en": "United Kingdom",
            "aliases": ["Британия", "Соединённое Королевство",
                        "Соединенное Королевство", "UK", "Great Britain",
                        "Великобритания и Северная Ирландия"],
            "continent": "Europe"},
    "FRA": {"answer": "Франция", "name_en": "France",
            "aliases": ["Французская Республика"], "continent": "Europe"},
    "BEL": {"answer": "Бельгия", "name_en": "Belgium",
            "aliases": ["Королевство Бельгия"], "continent": "Europe"},
    "BIH": {"answer": "Босния и Герцеговина",
            "name_en": "Bosnia and Herzegovina",
            "aliases": ["Босния", "Босния-Герцеговина"],
            "continent": "Europe"},
    "SRB": {"answer": "Сербия", "name_en": "Serbia",
            "aliases": ["Республика Сербия"], "continent": "Europe"},
    "PRT": {"answer": "Португалия", "name_en": "Portugal",
            "aliases": ["Португальская Республика"], "continent": "Europe"},
    "PNG": {"answer": "Папуа — Новая Гвинея",
            "name_en": "Papua New Guinea",
            "aliases": ["Папуа-Новая Гвинея", "Папуа Новая Гвинея",
                        "Папуа — Новая Гвинея"],
            "continent": "Oceania"},
    "GEO": {"answer": "Грузия", "name_en": "Georgia",
            "aliases": ["Грузия"], "continent": "Asia"},
    "USA": {"answer": "США", "name_en": "United States",
            "aliases": ["Соединённые Штаты", "Соединенные Штаты",
                        "Соединённые Штаты Америки",
                        "Соединенные Штаты Америки", "USA", "US",
                        "Соединённые Штаты Америки (США)"],
            "continent": "North America"},
    "RUS": {"answer": "Россия", "name_en": "Russia",
            "aliases": ["Российская Федерация", "РФ"],
            "continent": "Asia"},
    "CHN": {"answer": "Китай", "name_en": "China",
            "aliases": ["Китайская Народная Республика", "КНР",
                        "People's Republic of China"],
            "continent": "Asia"},
    "KOR": {"answer": "Южная Корея", "name_en": "South Korea",
            "aliases": ["Республика Корея", "Южная Корея",
                        "Корея Южная"], "continent": "Asia"},
    "PRK": {"answer": "Северная Корея", "name_en": "North Korea",
            "aliases": ["КНДР",
                        "Корейская Народно-Демократическая "
                        "Республика", "Корея Северная"],
            "continent": "Asia"},
    "TWN": {"answer": "Тайвань", "name_en": "Taiwan",
            "aliases": ["Тайвань", "Китайская Республика"],
            "continent": "Asia"},
    "BLR": {"answer": "Беларусь", "name_en": "Belarus",
            "aliases": ["Белоруссия", "Республика Беларусь"],
            "continent": "Europe"},
    "MDA": {"answer": "Молдова", "name_en": "Moldova",
            "aliases": ["Молдавия", "Республика Молдова"],
            "continent": "Europe"},
    "CZE": {"answer": "Чехия", "name_en": "Czechia",
            "aliases": ["Чешская Республика", "Чехия"],
            "continent": "Europe"},
    "SVK": {"answer": "Словакия", "name_en": "Slovakia",
            "aliases": ["Словацкая Республика"], "continent": "Europe"},
    "MKD": {"answer": "Северная Македония",
            "name_en": "North Macedonia",
            "aliases": ["Македония"], "continent": "Europe"},
    "TUR": {"answer": "Турция", "name_en": "Turkey",
            "aliases": ["Турецкая Республика", "Туркей"],
            "continent": "Asia"},
    "CIV": {"answer": "Кот-д’Ивуар", "name_en": "Côte d'Ivoire",
            "aliases": ["Кот-д Ивуар", "Кот д Ивуар", "Ивуар",
                        "Берег Слоновой Кости", "Cote d Ivoire"],
            "continent": "Africa"},
    "COD": {"answer": "Демократическая Республика Конго",
            "name_en": "Democratic Republic of the Congo",
            "aliases": ["ДР Конго", "ДРК", "Конго-Киншаса",
                        "Демократическая Республика Конго"],
            "continent": "Africa"},
    "COG": {"answer": "Республика Конго",
            "name_en": "Republic of the Congo",
            "aliases": ["Конго-Браззавиль", "Конго (Браззавиль)",
                        "Республика Конго"], "continent": "Africa"},
    "GIN": {"answer": "Гвинея", "name_en": "Guinea",
            "aliases": ["Гвинейская Республика"], "continent": "Africa"},
    "GNQ": {"answer": "Экваториальная Гвинея",
            "name_en": "Equatorial Guinea",
            "aliases": ["Экв. Гвинея", "Экваториальная Гвинея"],
            "continent": "Africa"},
    "GNB": {"answer": "Гвинея-Бисау", "name_en": "Guinea-Bissau",
            "aliases": ["Гвинея Бисау"], "continent": "Africa"},
    "HTI": {"answer": "Гаити", "name_en": "Haiti",
            "aliases": ["Республика Гаити"],
            "continent": "North America"},
    "TLS": {"answer": "Восточный Тимор", "name_en": "Timor-Leste",
            "aliases": ["Тимор-Лесте", "Тимор-Лесте", "Восточный Тимор"],
            "continent": "Asia"},
    "LAO": {"answer": "Лаос", "name_en": "Laos",
            "aliases": ["Лаосская Народно-Демократическая Республика",
                        "Лаосская НДР"], "continent": "Asia"},
    "VNM": {"answer": "Вьетнам", "name_en": "Vietnam",
            "aliases": ["Социалистическая Республика Вьетнам",
                        "Вьетнам"], "continent": "Asia"},
    "IRN": {"answer": "Иран", "name_en": "Iran",
            "aliases": ["Исламская Республика Иран", "Иран"],
            "continent": "Asia"},
    "SYR": {"answer": "Сирия", "name_en": "Syria",
            "aliases": ["Сирийская Арабская Республика", "Сирия"],
            "continent": "Asia"},
    "VEN": {"answer": "Венесуэла", "name_en": "Venezuela",
            "aliases": ["Боливарианская Республика Венесуэла"],
            "continent": "South America"},
    "BOL": {"answer": "Боливия", "name_en": "Bolivia",
            "aliases": ["Многонациональное Государство Боливия"],
            "continent": "South America"},
    "TZA": {"answer": "Танзания", "name_en": "Tanzania",
            "aliases": ["Объединённая Республика Танзания",
                        "Объединенная Республика Танзания"],
            "continent": "Africa"},
    "SDS": {"answer": "Южный Судан", "name_en": "South Sudan",
            "aliases": ["Республика Южный Судан", "S. Sudan"],
            "continent": "Africa"},
    "SDN": {"answer": "Судан", "name_en": "Sudan",
            "aliases": ["Республика Судан"], "continent": "Africa"},
    "MRT": {"answer": "Мавритания", "name_en": "Mauritania",
            "aliases": ["Исламская Республика Мавритания"],
            "continent": "Africa"},
    "DOM": {"name_en": "Dominican Republic",
            "aliases": ["Dominican Rep.", "Доминикана"],
            "continent": "North America"},
    "VCT": {"name_en": "Saint Vincent and the Grenadines",
            "aliases": ["St. Vincent and the Grenadines",
                        "St. Vin. and the Grenadines",
                        "St. Vincent & the Grenadines"],
            "continent": "North America"},
    "KNA": {"name_en": "Saint Kitts and Nevis",
            "aliases": ["St. Kitts and Nevis",
                        "Saint Christopher and Nevis"],
            "continent": "North America"},
    "CAF": {"name_en": "Central African Republic",
            "aliases": ["Central African Rep.", "ЦАР"],
            "continent": "Africa"},
    "MHL": {"name_en": "Marshall Islands",
            "aliases": ["Marshall Is."], "continent": "Oceania"},
    "SLB": {"name_en": "Solomon Islands",
            "aliases": ["Solomon Is."], "continent": "Oceania"},
}
EXCLUDE_ADM0 = {"TWN", "SOL", "CYN", "ESH", "KOS", "ISR", "SAH",
                "ATA", "KAS"}
EXCLUDE_TYPES = {"Dependency", "Disputed", "Indeterminate"}
INCLUDE_TYPES = {"Sovereign country", "Country", "Sovereignty",
                 "Geo unit"}


def _is_un_member(un: str | None) -> bool:
    return bool(un) and un not in ("-099", "")


def _add_feature(groups: dict, key: str, feat: dict) -> None:
    p = feat["properties"]
    g = groups.setdefault(key, {"features": [], "props": [],
                                "un": set(), "types": set()})
    g["features"].append(feat["geometry"])
    g["props"].append(p)
    g["un"].add(str(p.get("UN_A3") or ""))
    g["types"].add(str(p.get("TYPE") or ""))


def collect_groups(features: list[dict]) -> dict[str, dict]:
    groups: dict[str, dict] = {}
    for feat in features:
        p = feat.get("properties") or {}
        if int(p.get("HOMEPART") or -99) != 1:
            continue
        ftype = str(p.get("TYPE") or "")
        if ftype in EXCLUDE_TYPES or ftype not in INCLUDE_TYPES:
            continue
        adm = str(p.get("ADM0_A3") or "")
        if not adm or adm == "-99" or adm in EXCLUDE_ADM0:
            continue
        if ftype == "Geo unit":
            if adm not in GEO_UNIT_COUNTRIES:
                continue
        else:
            if not _is_un_member(str(p.get("UN_A3") or "")):
                continue
            if str(p.get("ISO_A3") or "") == "-99":
                continue
        _add_feature(groups, adm, feat)
    return groups


def _pick_props(g: dict) -> dict:
    order = {"Sovereign country": 0, "Country": 1, "Sovereignty": 2,
             "Geo unit": 3}
    return sorted(g["props"],
                  key=lambda p: order.get(str(p.get("TYPE") or ""),
                                          9))[0]


def _aliases(answer: str, name_en: str, extra: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for a in [answer] + list(extra) + [name_en]:
        s = str(a or "").strip()
        if not s or len(s) > 120:
            continue
        n = _norm(s)
        if not n or n in seen:
            continue
        seen.add(n)
        out.append(s)
    return out[:20]


def _difficulty(stats: dict, crosses: bool) -> str:
    area = float(stats.get("area_km2") or 0)
    parts = int(stats.get("parts") or 0)
    lat_span = float(stats.get("lat_span") or 0)
    if area < 20_000 or parts > 80 or crosses or lat_span > 58:
        return "hard"
    if area < 320_000 or parts > 18:
        return "medium"
    return "easy"


def _crosses_antimeridian(features: list[dict]) -> bool:
    for geom in features:
        gtype = geom.get("type")
        coords = geom.get("coordinates") or []
        polys = coords if gtype == "MultiPolygon" else [coords]
        for poly in polys:
            ring = (poly or [[]])[0] or []
            lons = [float(pt[0]) for pt in ring if pt]
            if lons and min(lons) < -160 and max(lons) > 160:
                return True
    return False


def _asset_id(answer: str, eid_seed: str) -> str:
    h = hashlib.sha256(f"{eid_seed}:{answer}".encode("utf-8")) \
        .hexdigest()[:16]
    return f"outline_{h}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--geojson-dir", required=True,
                    help="каталог с ne_50m_admin_0_map_units.geojson")
    ap.add_argument("--min-area-km2", type=float,
                    default=MIN_AREA_KM2)
    args = ap.parse_args()

    data = load_geojson(Path(args.geojson_dir) / MAP_FILE)
    groups = collect_groups(data.get("features") or [])

    entries = []
    skipped = []
    for adm, g in sorted(groups.items()):
        polys = collect_polygons(g["features"])
        stats = geometry_stats(polys)
        if stats["parts"] <= 0 \
                or float(stats["area_km2"]) < args.min_area_km2:
            skipped.append((adm, stats.get("area_km2")))
            continue
        props = _pick_props(g)
        ov = OVERRIDES.get(adm, {})
        name_ru = str(props.get("NAME_RU") or props.get("NAME") or adm)
        name_en = str(ov.get("name_en") or props.get("NAME") or "")
        answer = str(ov.get("answer") or name_ru).strip()
        continent = str(ov.get("continent")
                        or props.get("CONTINENT") or "")
        entries.append({
            "adm0": adm,
            "answer": answer,
            "accepted": _aliases(answer, name_en,
                                 ov.get("aliases") or []),
            "category": CONTINENT_RU.get(continent, "Европа"),
            "difficulty": _difficulty(
                stats, _crosses_antimeridian(g["features"])),
            "polys": polys,
            "stats": stats,
        })

    entries.sort(key=lambda e: (e["answer"], e["adm0"]))

    # Рендерим PNG во временные байты, чтобы asset_id/manifest
    # строились по содержимому, а не по имени.
    rendered: list[tuple[dict, bytes]] = []
    tmp = Path(args.geojson_dir) / "_outline_quiz_tmp"
    tmp.mkdir(exist_ok=True)
    try:
        for i, e in enumerate(entries, 1):
            out = tmp / f"oq_{i:04d}.png"
            render_png(e["polys"], out)
            rendered.append((e, out.read_bytes()))
    finally:
        for p in tmp.glob("*.png"):
            p.unlink()
        try:
            tmp.rmdir()
        except OSError:
            pass

    # Manifest через общий event_media.build_manifest — opaque
    # <sha256[:16]>.png, sha256/bytes/mime/rights.
    files = {}
    rights = {}
    catalog_entries = []
    for i, (e, blob) in enumerate(rendered, 1):
        eid = f"oq_{i:04d}"
        aid = _asset_id(e["answer"], eid)
        files[aid] = blob
        rights[aid] = {
            "mime": "image/png",
            "source": "Natural Earth 1:50m admin-0 map units "
                      "(public domain) — rendered silhouette",
            "license": "Public domain (Natural Earth)",
            "upstream": "https://www.naturalearthdata.com",
        }
        catalog_entries.append({
            "id": eid,
            "enabled": True,
            "difficulty": e["difficulty"],
            "category": e["category"],
            "answer": e["answer"],
            "accepted": e["accepted"],
            "media": {"outline": aid},
        })

    built = event_media.build_manifest(GAME_ID, files, rights)
    OUT_MEDIA.mkdir(parents=True, exist_ok=True)
    # Чистим старые файлы манифеста (opaque-имена могут меняться).
    for p in OUT_MEDIA.glob("*.png"):
        p.unlink()
    for fname, blob in built["files"].items():
        (OUT_MEDIA / fname).write_bytes(blob)
    (OUT_MEDIA / "manifest.json").write_text(
        json.dumps(built["manifest"], ensure_ascii=False,
                   indent=2) + "\n", encoding="utf-8")

    catalog = {
        "schema_version": 1,
        "content_version": CONTENT_VERSION,
        "locale": "ru",
        "game": GAME_ID,
        "source_note": "Natural Earth 1:50m admin-0 map units "
                       "(public domain); sovereign/homepart "
                       "countries only, disputed/indeterminate "
                       "excluded; PNG silhouettes rendered "
                       "offline.",
        "entries": catalog_entries,
    }
    OUT_CATALOG.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")

    by_diff = {}
    by_cat = {}
    for e in catalog_entries:
        by_diff[e["difficulty"]] = by_diff.get(e["difficulty"], 0) + 1
        by_cat[e["category"]] = by_cat.get(e["category"], 0) + 1
    print(f"entries={len(catalog_entries)} skipped={len(skipped)}")
    print("difficulty", by_diff)
    print("category", by_cat)
    if skipped:
        print("skipped sample", skipped[:10])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
