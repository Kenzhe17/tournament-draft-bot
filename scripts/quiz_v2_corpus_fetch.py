"""Quiz Time V2 corpus fetcher (Agent 07).

Собирает реальные SIQ-пакеты из публичного каталога SIBrowser
(https://www.sibrowser.ru/packages) в локальную папку corpus/.

Использование:
    python scripts/quiz_v2_corpus_fetch.py --out <dir> \
        --pages 1,50,100,... --per-page 5 --max-mb 4000

Для каждой скачанной страницы каталога берутся direct_download
ссылки ``/packages/<id>/direct_download``. Метаданные (id, name,
url, sha256, size) пишутся в ``<out>/manifest.jsonl`` — source of
truth для quiz_v2_corpus_packs.csv.

Никаких синтетических fixtures: качаются только реальные архивы.
Оригиналы не модифицируются (read-only download).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = "https://www.sibrowser.ru"
UA = {"User-Agent": "quiz-time-v2-corpus-audit/1.0 (research; contact: local)"}
PKG_RE = re.compile(r'href="(/packages/(\d+))"')
TITLE_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
TAG_RE = re.compile(r"<title>(.*?)</title>", re.S)


def _get(url: str, timeout: float = 30.0, retries: int = 3) -> bytes:
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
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


def _listing_ids(page: int) -> list[tuple[int, str]]:
    html = _get(f"{BASE}/packages?page={page}").decode("utf-8", "replace")
    seen: dict[int, str] = {}
    for m in PKG_RE.finditer(html):
        pid = int(m.group(2))
        if pid not in seen:
            seen[pid] = ""
    # titles: берём alt/text рядом — приближение; точное имя уточняется
    # при аудите из самого архива (package name).
    return sorted(seen.items())


def _package_title(pid: int) -> str:
    try:
        html = _get(f"{BASE}/packages/{pid}", timeout=20).decode(
            "utf-8", "replace")
        m = TITLE_RE.search(html)
        if m:
            return re.sub(r"<[^>]+>", "", m.group(1)).strip()
        m = TAG_RE.search(html)
        if m:
            return re.sub(r"\s*[|—-].*SIBrowser.*$", "", m.group(1)).strip()
    except Exception:
        pass
    return ""


def fetch_packs(out_dir: Path, pages: list[int], per_page: int,
                max_bytes: int, delay: float = 0.4) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.jsonl"
    done: set[str] = set()
    if manifest_path.exists():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["sha256"])
            except Exception:
                pass
    total = 0
    with manifest_path.open("a", encoding="utf-8") as mf:
        for page in pages:
            try:
                ids = _listing_ids(page)
            except Exception as e:
                print(f"page {page}: listing failed: {e}", file=sys.stderr)
                continue
            for pid, _ in ids[:per_page]:
                url = f"{BASE}/packages/{pid}/direct_download"
                try:
                    data = _get(url, timeout=120)
                except Exception as e:
                    print(f"pack {pid}: download failed: {e}",
                          file=sys.stderr)
                    mf.write(json.dumps({
                        "package_id": pid, "source_url": url,
                        "status": "download_failed", "error": str(e)[:200],
                    }, ensure_ascii=False) + "\n")
                    mf.flush()
                    continue
                sha = hashlib.sha256(data).hexdigest()
                if sha in done:
                    continue
                done.add(sha)
                total += len(data)
                if total > max_bytes:
                    print(f"byte budget {max_bytes} reached", file=sys.stderr)
                    return
                fname = f"sib_{pid}.siq"
                (out_dir / fname).write_bytes(data)
                rec = {
                    "package_id": pid,
                    "source_url": url,
                    "page_url": f"{BASE}/packages/{pid}",
                    "title": _package_title(pid),
                    "file": fname,
                    "sha256": sha,
                    "size_bytes": len(data),
                    "status": "downloaded",
                }
                mf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                mf.flush()
                print(f"[{len(done)}] {fname} {len(data)/1e6:.1f}MB "
                      f"{rec['title'][:50]}", flush=True)
                time.sleep(delay)
            time.sleep(delay)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--pages", required=True,
                    help="comma-separated page numbers or ranges a-b")
    ap.add_argument("--per-page", type=int, default=5)
    ap.add_argument("--max-mb", type=int, default=4000)
    ap.add_argument("--delay", type=float, default=0.4)
    args = ap.parse_args()

    pages: list[int] = []
    for part in args.pages.split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))
    fetch_packs(Path(args.out), pages, args.per_page,
                args.max_mb * 1024 * 1024, args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
