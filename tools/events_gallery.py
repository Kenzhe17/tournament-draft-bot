"""Generate a local HTML gallery for integrated event extensions."""
from __future__ import annotations

import html
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services import event_media  # noqa: E402
from services.event_types import registry  # noqa: E402

OUT = ROOT / "docs" / "events_gallery.html"
MEDIA_GAMES_ALL = True
NON_MEDIA_SAMPLE = 40
SECRET_KEYS = {
    "answer", "accepted", "answers", "correct", "solution", "explanation",
    "source_refs", "sources", "license", "rights", "params", "rule",
    "seed", "fingerprint", "asset", "assets", "media",
}
PUBLIC_KEYS = (
    "question", "prompt", "text", "riddle", "sequence", "clue", "emoji",
    "masked", "missing", "word", "phrase", "statement", "options", "items",
    "scene", "shot", "hint", "category", "difficulty", "format", "year",
    "work_id", "country", "country_code", "logo", "outline", "pattern",
)


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def rel_media(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(ROOT.resolve()).as_posix()
    except Exception:
        rel = path.as_posix()
    return "../" + rel if not rel.startswith("..") else rel


def field(entry: dict, *names: str):
    for n in names:
        v = entry.get(n)
        if v not in (None, "", [], {}):
            return v
    return None


def public_lines(entry: dict) -> list[str]:
    lines = []
    for k in PUBLIC_KEYS:
        v = entry.get(k)
        if v in (None, "", [], {}):
            continue
        if k in {"answer", "accepted"}:
            continue
        lines.append(f"<div class='kv'><b>{esc(k)}</b> {esc(v)}</div>")
    # Generic fallback: show scalar non-secret fields not already listed.
    shown = set(PUBLIC_KEYS) | SECRET_KEYS | {"id", "enabled"}
    for k, v in entry.items():
        if k in shown or v in (None, "", [], {}):
            continue
        if isinstance(v, (str, int, float, bool)):
            lines.append(f"<div class='kv'><b>{esc(k)}</b> {esc(v)}</div>")
    return lines


def secret_lines(entry: dict) -> list[str]:
    lines = []
    for k in ("answer", "accepted", "answers", "correct", "solution",
              "explanation", "difficulty", "category", "enabled",
              "source_refs", "sources", "license", "rights", "media_status",
              "format", "year", "work_id", "country", "country_code"):
        v = entry.get(k)
        if v in (None, "", [], {}):
            continue
        lines.append(f"<div class='kv'><b>{esc(k)}</b> {esc(v)}</div>")
    return lines


def media_html(gid: str, entry: dict) -> str:
    if not registry.get_spec(gid).media:
        return ""
    ids = event_media.entry_asset_ids(entry)
    out = []
    for aid in ids:
        ref = event_media.resolve(gid, aid)
        if not ref:
            out.append(f"<div class='missing'>media {esc(aid)} unresolved</div>")
            continue
        src = rel_media(ref.path)
        out.append(
            f"<figure><img loading='lazy' src='{esc(src)}' alt='{esc(aid)}'>"
            f"<figcaption>{esc(aid)} · {esc(ref.mime)} · "
            f"{esc(ref.rights.get('license') or ref.rights.get('status') or '')}</figcaption></figure>")
    return "<div class='media'>" + "".join(out) + "</div>"


def entry_card(gid: str, idx: int, e: dict) -> str:
    title = field(e, "question", "prompt", "riddle", "text", "word",
                  "phrase", "masked", "sequence", "clue", "emoji") or e.get("id") or f"#{idx}"
    meta = []
    for k in ("difficulty", "category", "enabled", "media_status", "format", "year"):
        if e.get(k) not in (None, "", [], {}):
            meta.append(f"{k}={esc(e.get(k))}")
    body = "".join(public_lines(e))
    secret = "".join(secret_lines(e))
    media = media_html(gid, e)
    return f"""
<article class='entry'>
  <h4>{esc(idx)}. {esc(title)}</h4>
  <div class='meta'>{' · '.join(meta)}</div>
  {media}
  <div class='public'>{body or '<i>no public fields</i>'}</div>
  <details><summary>Ответ / источники / лицензия</summary><div class='secret'>{secret or '<i>none</i>'}</div></details>
</article>"""


def sample_config_card(gid: str) -> str:
    spec = registry.get_spec(gid)
    if spec.catalog is not None:
        return ""
    rng = random.Random(20261130)
    try:
        cfg = spec.make_config({"type": "coins", "amount": 100}, {}, rng)
    except Exception as exc:
        return f"<p class='warn'>make_config sample failed: {esc(exc)}</p>"
    if not cfg:
        return "<p class='warn'>make_config returned None (fail-closed)</p>"
    try:
        pub = spec.public_payload(cfg)
    except Exception as exc:
        pub = {"error": str(exc)}
    try:
        rev = spec.reveal(cfg)
    except Exception as exc:
        rev = f"ERR {exc}"
    return f"""
<article class='entry sample'>
  <h4>Procedural sample</h4>
  <div class='public'><pre>{esc(json.dumps(pub, ensure_ascii=False, indent=2))}</pre></div>
  <details><summary>Reveal / config fingerprint</summary><div class='secret'>
    <div class='kv'><b>reveal</b> {esc(rev)}</div>
    <div class='kv'><b>fingerprint</b> {esc(cfg.get('fingerprint'))}</div>
  </div></details>
</article>"""


def game_section(gid: str) -> str:
    spec = registry.get_spec(gid)
    ui = spec.ui
    entries = []
    if spec.catalog:
        data = spec.catalog.bundled() or {}
        entries = data.get("entries") or []
    media_ids = set()
    if spec.media:
        man = event_media.bundled_manifest(gid) or {}
        media_ids = set(event_media.manifest_assets(man))
    cards = []
    if entries:
        limit = len(entries) if (spec.media and MEDIA_GAMES_ALL) else NON_MEDIA_SAMPLE
        for i, e in enumerate(entries[:limit], 1):
            cards.append(entry_card(gid, i, e))
        if len(entries) > limit:
            cards.append(f"<p class='more'>… ещё {len(entries)-limit} записей не показано (всего {len(entries)})</p>")
    else:
        cards.append(sample_config_card(gid))
    cat_n = len(entries) if entries else "procedural"
    media_n = len(media_ids) if media_ids else ("-" if not spec.media else 0)
    return f"""
<section class='game' id='{esc(gid)}'>
  <h2><span class='icon'>{esc(ui.icon)}</span> {esc(ui.title)} <code>{esc(gid)}</code></h2>
  <div class='stats'>catalog={esc(cat_n)} · media_assets={esc(media_n)} · duration={esc(spec.duration)}s · input={esc(spec.input_mode.value if hasattr(spec.input_mode,'value') else spec.input_mode)} · slowmode={esc(spec.slowmode)}</div>
  <p class='rule'>{esc(ui.rule)}</p>
  {''.join(cards)}
</section>"""


def main() -> int:
    registry.discover()
    ids = list(registry.extension_ids())
    sections = [game_section(g) for g in ids]
    missing = [g for g in ("plot_guess",) if g not in ids]
    missing_html = ""
    for g in missing:
        missing_html += f"""
<section class='game missing' id='{esc(g)}'><h2>{esc(g)}</h2>
<p class='warn'>BLOCKER: contract GameSpec/catalog/media not found in sprint-2 branches; not integrated (no stub).</p></section>"""
    doc = f"""<!doctype html><html lang='ru'><head><meta charset='utf-8'>
<title>r!z3 Events Expansion Gallery</title><style>
body{{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:24px;background:#0f1420;color:#e8ecf5}}
h1{{margin-bottom:4px}} .sub{{color:#9aa7bd;margin-bottom:24px}}
.game{{background:#171e2e;border:1px solid #2a3550;border-radius:14px;padding:18px;margin:18px 0}}
.game h2{{margin-top:0}} code{{color:#7cc7ff;font-size:.75em}}
.stats,.meta,.rule{{color:#aeb9cf;font-size:.9em}} .meta{{margin:6px 0}}
.entry{{background:#101623;border:1px solid #26314a;border-radius:10px;padding:12px;margin:10px 0}}
.entry h4{{margin:.2em 0}} .kv{{margin:2px 0;font-size:.92em}} .kv b{{color:#8fb8ff}}
.public{{margin-top:8px}} .secret{{margin-top:8px;color:#d7e0f0}}
.media{{display:flex;flex-wrap:wrap;gap:10px;margin:10px 0}}
figure{{margin:0;max-width:220px}} img{{width:100%;border-radius:8px;border:1px solid #33415e}}
figcaption{{font-size:.75em;color:#93a1bb;margin-top:4px}} .missing,.warn,.more{{color:#ffcf7a}}
details{{margin-top:8px}} summary{{cursor:pointer;color:#9cc2ff}}
pre{{white-space:pre-wrap;background:#0b0f18;padding:8px;border-radius:8px}}
</style></head><body>
<h1>r!z3 Spontaneous Events — integration gallery</h1>
<div class='sub'>Generated from integration/events-expansion registry. Answers/sources are collapsed. Media paths are local relative paths.</div>
{''.join(sections)}{missing_html}
</body></html>"""
    OUT.write_text(doc, encoding="utf-8")
    print(OUT)
    print("games", len(ids), "missing", missing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
