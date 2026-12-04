"""Quiz Time V2 corpus fetcher — firepacks.net (Agent 07).

Альтернативный публичный каталог SIQ-паков. Использует
публичный JSON API ``/api/packages`` (пагинация page/pageSize,
сортировки new/old/id). У каждого пакета есть ``url`` — прямой
VK-doc URL на .siq архив (доступен без авторизации).

Использование:
    python scripts/quiz_v2_corpus_fetch_firepacks.py \
        --out <dir> --pages 1-10 --per-page 25 --sort old \
        --max-mb 2500

Манифест общий: ``<out>/manifest.jsonl`` (source = "firepacks").
Дедупликация по SHA-256, оригиналы не модифицируются.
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

BASE = "https://firepacks.net"
UA = {"User-Agent": "Mozilla/5.0 (quiz-time-v2-corpus-audit)",
      "Accept": "application/json"}


def _get(url: str, timeout: float = 30.0, retries: int = 3,
         max_bytes: int = 400 * 1024 * 1024) -> bytes:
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
                print(f"  HTTP {e.code} on {url}, retry in {wait}s",
                      file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(min(2 ** attempt * 3, 30))
    raise last  # type: ignore[misc]


def _api_page(page: int, per_page: int, sort: str) -> list[dict]:
    url = (f"{BASE}/api/packages?sort={sort}&dir=asc"
           f"&page={page}&pageSize={per_page}")
    data = json.loads(_get(url, timeout=30).decode("utf-8", "replace"))
    return data.get("packages") or []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--pages", required=True,
                    help="comma-separated page numbers or ranges a-b")
    ap.add_argument("--per-page", type=int, default=25)
    ap.add_argument("--sort", default="old",
                    choices=["old", "new", "id"])
    ap.add_argument("--max-mb", type=int, default=2500)
    ap.add_argument("--delay", type=float, default=0.4)
    args = ap.parse_args()

    pages: list[int] = []
    for part in args.pages.split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.jsonl"
    done: set[str] = set()
    known_files: set[str] = set()
    seen_ids: set[str] = set()
    if manifest_path.exists():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("sha256"):
                done.add(r["sha256"])
            if r.get("file"):
                known_files.add(r["file"])
            if r.get("package_id"):
                seen_ids.add(str(r["package_id"]))
    for f in out_dir.glob("*.siq"):
        known_files.add(f.name)

    total = 0
    max_bytes = args.max_mb * 1024 * 1024
    n_new = 0
    with manifest_path.open("a", encoding="utf-8") as mf:
        for page in pages:
            try:
                items = _api_page(page, args.per_page, args.sort)
            except Exception as e:
                print(f"page {page}: api failed: {e}", file=sys.stderr)
                continue
            if not items:
                print(f"page {page}: empty", file=sys.stderr)
                continue
            for it in items:
                pid = str(it.get("id") or it.get("packKey") or "")
                key = f"fp_{pid}"
                if key in seen_ids:
                    continue
                seen_ids.add(key)
                dl_url = it.get("url") or ""
                slug = it.get("slug") or ""
                page_url = f"{BASE}/pack/{pid}-{slug}" if slug else ""
                name = it.get("name") or ""
                meta = {
                    "package_id": key,
                    "source": "firepacks",
                    "source_url": dl_url,
                    "page_url": page_url,
                    "title": name,
                    "file_name_in_archive": it.get("fileName") or "",
                    "pack_date": it.get("packDate") or "",
                    "question_count_api": it.get("questionCount"),
                    "content_stat_api": it.get("contentStat"),
                    "size_bytes_api": it.get("size"),
                    "primary_topic": it.get("primaryTopic"),
                }
                if not dl_url:
                    mf.write(json.dumps({**meta,
                                         "status": "no_download_url"},
                                        ensure_ascii=False) + "\n")
                    mf.flush()
                    continue
                try:
                    data = _get(dl_url, timeout=180, retries=1)
                except Exception as e:
                    print(f"{key}: download failed: {e}", file=sys.stderr)
                    mf.write(json.dumps({**meta,
                                         "status": "download_failed",
                                         "error": str(e)[:200]},
                                        ensure_ascii=False) + "\n")
                    mf.flush()
                    continue
                if len(data) < 1000 or not data.startswith(b"PK"):
                    print(f"{key}: not a zip ({len(data)}B)",
                          file=sys.stderr)
                    mf.write(json.dumps({**meta,
                                         "status": "not_a_zip",
                                         "size_bytes": len(data)},
                                        ensure_ascii=False) + "\n")
                    mf.flush()
                    continue
                sha = hashlib.sha256(data).hexdigest()
                if sha in done:
                    mf.write(json.dumps({**meta, "sha256": sha,
                                         "status": "duplicate_sha256"},
                                        ensure_ascii=False) + "\n")
                    mf.flush()
                    continue
                done.add(sha)
                total += len(data)
                if total > max_bytes:
                    print("byte budget reached", file=sys.stderr)
                    return 0
                fname_out = f"fp_{pid}.siq"
                if fname_out in known_files:
                    fname_out = f"fp_{pid}_{sha[:8]}.siq"
                known_files.add(fname_out)
                (out_dir / fname_out).write_bytes(data)
                mf.write(json.dumps({**meta, "file": fname_out,
                                     "sha256": sha,
                                     "size_bytes": len(data),
                                     "status": "downloaded"},
                                    ensure_ascii=False) + "\n")
                mf.flush()
                n_new += 1
                print(f"[{n_new}] {fname_out} {len(data)/1e6:.1f}MB "
                      f"{name[:50]}", flush=True)
                time.sleep(args.delay)
            time.sleep(args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
