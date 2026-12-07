"""Quiz Time V3 — targeted content discovery (dorama/kpop/mobile).

Реальный контент, не реклассификация: сканирует публичный каталог
firepacks.net API, фильтрует пакеты по ключевым словам контента,
скачивает .siq-кандидаты и валидирует их offline через
``import_siq_v2_file`` + taxonomy classify. Ничего не импортирует
в БД и не трогает production.

Использование:
    python scripts/qt3_content_discovery.py --stage catalog
    python scripts/qt3_content_discovery.py --stage download \
        --max-packs 30 --max-mb 400
    python scripts/qt3_content_discovery.py --stage validate

Артефакты в --out (default data/qt3_content_discovery/):
    catalog.jsonl       — все пакеты каталога с метаданными
    candidates.jsonl    — пакеты, попавшие под keyword-фильтр
    packs/*.siq         — скачанные архивы
    manifest.jsonl      — download-манифест (sha256, size)
    validation.json     — итог offline-валидации по топикам
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BASE = "https://firepacks.net"
UA = {"User-Agent": "Mozilla/5.0 (quiz-time-v3-content-audit)",
      "Accept": "application/json"}

# Ключевые слова по названию/описанию пакета. Русские формы +
# транслит + английские варианты — каталоги пишут вперемешку.
KEYWORDS = {
    "dorama": ["дорам", "dorama", "корейск", "k-drama", "kdrama",
               "k_dorama", "тайландск", "thailand drama",
               "азиатск сериал"],
    "kpop": ["k-pop", "kpop", "кей-поп", "кей поп", "k pop",
             "бтс", "bts", "blackpink", "блэкпинк", "эксо", "exo",
             "twice", "трайс", "newjeans", "-stray kids",
             "stray kids", "айдов", "idol", "айдо", "k-pop",
             "korean pop", "корейск поп", "aespa", "ive",
             "(gidle)", "gidle", "seventeen", "серебрянник"],
    "mobile": ["мобайл", "mobile", "мобильн", "смартфон",
               "android", "андроид", "ios", "айфон",
               "мобильные игры"],
    "free_fire": ["free fire", "фри файр", "фрифайр", "ff "],
    "brawl": ["brawl stars", "бравл", "бравл старс"],
    "pubg_mobile": ["pubg mobile", "пубг мобайл", "pubg mobile"],
}


def _get(url: str, timeout: float = 30.0, retries: int = 3,
         max_bytes: int = 500 * 1024 * 1024) -> bytes:
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read(max_bytes + 1)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504):
                wait = min(2 ** attempt * 5, 60)
                print(f"  HTTP {e.code} on {url}, retry {wait}s",
                      file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(min(2 ** attempt * 3, 30))
    raise last  # type: ignore[misc]


def _api_page(page: int, per_page: int, sort: str) -> tuple[list[dict], int]:
    url = (f"{BASE}/api/packages?sort={sort}&dir=asc"
           f"&page={page}&pageSize={per_page}")
    data = json.loads(_get(url, timeout=30).decode("utf-8", "replace"))
    pkgs = data.get("packages") or []
    total = int(data.get("total") or data.get("totalCount") or 0)
    return pkgs, total


def _match_keywords(text: str) -> list[str]:
    low = (text or "").lower()
    return [cat for cat, kws in KEYWORDS.items()
            if any(k in low for k in kws)]


def stage_catalog(out: Path, per_page: int, sort: str) -> None:
    cat_path = out / "catalog.jsonl"
    cand_path = out / "candidates.jsonl"
    done_ids: set[str] = set()
    if cat_path.exists():
        for line in cat_path.read_text(encoding="utf-8").splitlines():
            try:
                done_ids.add(str(json.loads(line).get("id")))
            except Exception:
                continue
    page = 1
    total = 0
    n_new = n_cand = 0
    with cat_path.open("a", encoding="utf-8") as cf, \
            cand_path.open("a", encoding="utf-8") as xf:
        while True:
            try:
                items, total = _api_page(page, per_page, sort)
            except Exception as e:
                print(f"page {page}: api failed: {e}", file=sys.stderr)
                break
            if not items:
                break
            for it in items:
                pid = str(it.get("id") or "")
                if not pid or pid in done_ids:
                    continue
                done_ids.add(pid)
                name = it.get("name") or ""
                desc = it.get("description") or it.get("shortDescription") or ""
                cats = _match_keywords(f"{name} {desc}")
                rec = {
                    "id": pid,
                    "name": name,
                    "slug": it.get("slug") or "",
                    "url": it.get("url") or "",
                    "question_count": it.get("questionCount"),
                    "content_stat": it.get("contentStat"),
                    "pack_date": it.get("packDate") or "",
                    "categories": cats,
                    "page_url": (f"{BASE}/pack/{pid}-"
                                 f"{it.get('slug') or ''}"),
                }
                cf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n_new += 1
                if cats:
                    xf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    n_cand += 1
            print(f"page {page}: +{len(items)} (total {total}) "
                  f"new={n_new} candidates={n_cand}", flush=True)
            if len(done_ids) >= total or page * per_page >= total + per_page:
                break
            page += 1
            time.sleep(0.3)
    print(f"catalog done: scanned={len(done_ids)} total={total} "
          f"new={n_new} candidates={n_cand}")


def stage_download(out: Path, max_packs: int, max_mb: int,
                   per_cat: int) -> None:
    cand_path = out / "candidates.jsonl"
    packs_dir = out / "packs"
    packs_dir.mkdir(parents=True, exist_ok=True)
    man_path = out / "manifest.jsonl"
    done_sha: set[str] = set()
    have_ids: set[str] = set()
    if man_path.exists():
        for line in man_path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                if r.get("sha256"):
                    done_sha.add(r["sha256"])
                have_ids.add(str(r.get("id")))
            except Exception:
                continue
    cands: list[dict] = []
    if cand_path.exists():
        for line in cand_path.read_text(encoding="utf-8").splitlines():
            try:
                cands.append(json.loads(line))
            except Exception:
                continue
    # Ранжирование: больше вопросов + свежие + покрытие категорий.
    def score(c: dict) -> float:
        qc = float(c.get("question_count") or 0)
        cats = len(c.get("categories") or [])
        return qc * (1 + 0.3 * cats)
    cands.sort(key=score, reverse=True)
    # per_cat квота — чтобы одна категория не съела весь лимит.
    picked: list[dict] = []
    per: dict[str, int] = {}
    for c in cands:
        pid = str(c.get("id"))
        if pid in have_ids:
            continue
        for cat in (c.get("categories") or ["_"]):
            if per.get(cat, 0) < per_cat:
                per[cat] = per.get(cat, 0) + 1
                picked.append(c)
                break
        if len(picked) >= max_packs:
            break
    budget = max_mb * 1024 * 1024
    total_bytes = 0
    n_ok = n_fail = 0
    with man_path.open("a", encoding="utf-8") as mf:
        for c in picked:
            pid = str(c.get("id"))
            url = c.get("url") or ""
            if not url:
                n_fail += 1
                continue
            fname = f"fp_{pid}.siq"
            fpath = packs_dir / fname
            try:
                data = _get(url, timeout=120)
            except Exception as e:
                print(f"  {pid} {c.get('name','')[:40]}: DL FAIL {e}",
                      file=sys.stderr)
                n_fail += 1
                continue
            if len(data) > 500 * 1024 * 1024:
                print(f"  {pid}: too large {len(data)}", file=sys.stderr)
                n_fail += 1
                continue
            if total_bytes + len(data) > budget:
                print(f"  budget exhausted at {pid}", file=sys.stderr)
                break
            digest = hashlib.sha256(data).hexdigest()
            if digest in done_sha:
                continue
            fpath.write_bytes(data)
            total_bytes += len(data)
            done_sha.add(digest)
            rec = {"id": pid, "name": c.get("name"),
                   "url": url, "file": fname, "sha256": digest,
                   "size": len(data),
                   "categories": c.get("categories"),
                   "question_count_api": c.get("question_count")}
            mf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            mf.flush()
            n_ok += 1
            print(f"  [{n_ok}] {pid} {str(c.get('name'))[:50]} "
                  f"{len(data)//1024}KB cats={c.get('categories')}",
                  flush=True)
            time.sleep(0.4)
    print(f"download done: ok={n_ok} fail={n_fail} "
          f"bytes={total_bytes//1024//1024}MB")


def stage_validate(out: Path) -> None:
    packs_dir = out / "packs"
    media_root = out / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    results = []
    for p in sorted(packs_dir.glob("*.siq")):
        rec = {"file": p.name}
        try:
            from services.quiz_time.v2.importer import (
                import_siq_v2_file, SiqV2ImportError)
            from services.quiz_time.v2 import contracts as C
            from services.quiz_taxonomy import (
                taxonomy_for_question_ir as tax_ir)
            res = import_siq_v2_file(p, media_dir=media_root)
            pkg = res.package
            rec["import"] = "ok"
            rec["questions"] = sum(
                1 for _ in pkg.iter_questions())
            topics: dict[str, int] = {}
            playable = 0
            for q in pkg.iter_questions():
                try:
                    t = tax_ir(q)
                except Exception:
                    t = None
                tops = (getattr(t, "topics", None)
                        or (t.get("topics") if isinstance(t, dict)
                            else []) or [])
                for tp in tops:
                    topics[tp] = topics.get(tp, 0) + 1
                spec = getattr(q, "answer", None)
                if spec is not None:
                    playable += 1
            rec["topics"] = topics
            rec["with_answer"] = playable
        except Exception as e:
            rec["import"] = f"fail: {type(e).__name__}: {e}"
        results.append(rec)
        print(f"{p.name}: {rec.get('import')} "
              f"q={rec.get('questions')} topics={len(rec.get('topics') or {})}",
              flush=True)
    (out / "validation.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"validation -> {out / 'validation.json'}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True,
                    choices=["catalog", "download", "validate",
                             "all"])
    ap.add_argument("--out", default="data/qt3_content_discovery")
    ap.add_argument("--per-page", type=int, default=100)
    ap.add_argument("--sort", default="old",
                    choices=["old", "new", "id"])
    ap.add_argument("--max-packs", type=int, default=30)
    ap.add_argument("--max-mb", type=int, default=400)
    ap.add_argument("--per-cat", type=int, default=8)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stages = (["catalog", "download", "validate"]
              if args.stage == "all" else [args.stage])
    for st in stages:
        print(f"=== stage {st} ===", flush=True)
        if st == "catalog":
            stage_catalog(out, args.per_page, args.sort)
        elif st == "download":
            stage_download(out, args.max_packs, args.max_mb,
                           args.per_cat)
        else:
            stage_validate(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
