#!/usr/bin/env python3
"""Detailed inventory for the 23 event-game branches.

Read-only: scans local branches/worktrees plus remote heads and reports
commits, owned/shared files, catalog/media/test presence and defects.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events_integration as ei  # noqa: E402


def sh(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True)
    return p.stdout if p.returncode == 0 else ""


def remote_heads(repo: Path) -> dict[str, str]:
    out = sh(repo, "ls-remote", "--heads", "origin")
    heads = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[11:]] = sha.strip()
    return heads


def is_ancestor(repo: Path, anc: str, desc: str) -> bool:
    return subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", anc, desc],
        capture_output=True).returncode == 0


def rev(repo: Path, ref: str) -> str | None:
    p = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", ref],
                       text=True, capture_output=True)
    return p.stdout.strip() if p.returncode == 0 else None


def diff_names(repo: Path, base: str, head: str) -> list[str]:
    p = subprocess.run(["git", "-C", str(repo), "diff", "--name-only", f"{base}...{head}"],
                       text=True, capture_output=True)
    return [x.strip().replace("\\", "/") for x in p.stdout.splitlines() if x.strip()] if p.returncode == 0 else []


def commits_ahead(repo: Path, base: str, head: str) -> int:
    p = subprocess.run(["git", "-C", str(repo), "rev-list", "--count", f"{base}..{head}"],
                       text=True, capture_output=True)
    try:
        return int(p.stdout.strip())
    except Exception:
        return -1


def media_stats(repo: Path, game: dict[str, Any], head: str | None,
                wt: Path | None) -> dict[str, Any]:
    media_dir = game.get("media_dir")
    if not media_dir:
        return {"required": bool(game.get("media_required")), "files": 0, "bytes": 0, "manifest": False}
    files = 0
    size = 0
    manifest = False
    if wt is not None and (wt / media_dir).exists():
        for p in (wt / media_dir).rglob("*"):
            if p.is_file():
                files += 1
                size += p.stat().st_size
                if p.name == "manifest.json":
                    manifest = True
    elif head:
        out = sh(repo, "ls-tree", "-r", "-l", head, "--", media_dir)
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) != 2 or " blob " not in parts[0]:
                continue
            meta = parts[0].split()
            try:
                size += int(meta[3])
            except Exception:
                pass
            files += 1
            if parts[1].endswith("manifest.json"):
                manifest = True
    return {"required": bool(game.get("media_required")), "files": files,
            "bytes": size, "manifest": manifest}


def catalog_stats(repo: Path, game: dict[str, Any], head: str | None,
                  wt: Path | None) -> dict[str, Any]:
    cat = game.get("catalog_path")
    if not cat:
        return {"required": False, "present": False, "entries": None}
    text = ei.read_text(repo, head, cat, wt)
    if text is None:
        return {"required": True, "present": False, "entries": None}
    try:
        data = json.loads(text)
        entries = data.get("entries") if isinstance(data, dict) else None
        return {"required": True, "present": True,
                "entries": len(entries) if isinstance(entries, list) else None}
    except Exception:
        return {"required": True, "present": True, "entries": None, "invalid": True}


def classify_paths(game: dict[str, Any], paths: list[str]) -> tuple[list[str], list[str]]:
    shared, unknown = [], []
    for p in paths:
        kind = ei.classify_change(game, p)
        if kind == "shared":
            shared.append(p)
        elif kind == "unknown":
            unknown.append(p)
    return shared, unknown


def inventory_game(repo: Path, game: dict[str, Any], reg: dict[str, Any],
                   heads: dict[str, str]) -> dict[str, Any]:
    branch = game["expected_branch"]
    wt = ei.worktree_for_branch(repo, branch)
    local = rev(repo, f"refs/heads/{branch}")
    remote = heads.get(branch)
    head = local or remote
    foundation = reg.get("foundation_sha")
    prod = reg.get("production_base") or "origin/feat/classic-riz3-cv2"
    contains_foundation = bool(head and foundation and is_ancestor(repo, foundation, head))
    if head and contains_foundation:
        base = foundation
    elif head:
        base = ei.merge_base(repo, prod, head) or prod
    else:
        base = None
    committed = diff_names(repo, base, head) if base and head else []
    wt_changes = ei.worktree_changes(wt) if wt else []
    c_shared, c_unknown = classify_paths(game, committed)
    w_shared, w_unknown = classify_paths(game, wt_changes)
    spec_present = ei.path_exists(repo, head, game["spec_path"], wt)
    cat = catalog_stats(repo, game, head, wt)
    tests = ei.matching_files(repo, head, wt, game.get("test_glob") or f"tests/test_event_{game['game_id']}*.py")
    media = media_stats(repo, game, head, wt)
    defects = []
    if not branch_exists(repo, branch):
        defects.append("branch missing")
    if head and not contains_foundation:
        defects.append("not based on foundation SHA")
    if committed and (c_shared or c_unknown):
        defects.append("committed non-owned files")
    if wt_changes and (w_shared or w_unknown):
        defects.append("uncommitted non-owned files")
    if not spec_present:
        defects.append("missing contract spec")
    if cat.get("required") and not cat.get("present"):
        defects.append("missing catalog")
    elif cat.get("present") and cat.get("entries") is None:
        defects.append("invalid catalog")
    if media.get("required") and not media.get("manifest"):
        defects.append("missing media manifest/files")
    if not tests:
        defects.append("missing contract tests")
    return {
        "session": game.get("session"), "game_id": game["game_id"],
        "title": game.get("title"), "branch": branch,
        "local_sha": local, "remote_sha": remote, "head": head,
        "worktree": str(wt) if wt else None,
        "contains_foundation": contains_foundation,
        "commits_ahead_prod": commits_ahead(repo, prod, head) if head else 0,
        "commits_ahead_foundation": commits_ahead(repo, foundation, head) if head and foundation else 0,
        "base": base,
        "committed_files": len(committed),
        "committed_shared": c_shared[:10], "committed_unknown": c_unknown[:10],
        "worktree_files": len(wt_changes),
        "worktree_shared": w_shared[:10], "worktree_unknown": w_unknown[:10],
        "spec_present": spec_present, "catalog": cat, "tests": tests,
        "media": media, "defects": defects,
    }


def branch_exists(repo: Path, branch: str) -> bool:
    return rev(repo, f"refs/heads/{branch}") is not None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--registry", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--markdown", action="store_true")
    args = ap.parse_args(argv)
    repo = args.repo.resolve()
    reg = ei.load_registry((args.registry or repo / ei.DEFAULT_REGISTRY).resolve())
    heads = remote_heads(repo)
    rows = [inventory_game(repo, g, reg, heads) for g in reg["games"]]
    if args.json:
        print(json.dumps({"foundation_sha": reg.get("foundation_sha"), "games": rows},
                         ensure_ascii=False, indent=2))
    else:
        print("| # | game_id | branch | head | foundation | commits+prod/+foundation | files | catalog | media | tests | defects |")
        print("|---:|---|---|---|---|---:|---:|---:|---:|---:|---|")
        for r in rows:
            cat = r["catalog"]
            cat_cell = "n/a" if not cat.get("required") else (str(cat.get("entries")) if cat.get("present") else "missing")
            media = r["media"]
            media_cell = "n/a" if not media.get("required") else f"{media['files']}f/{media['bytes']//1024}K"
            print(f"| {r['session']} | `{r['game_id']}` | `{r['branch']}` | `{str(r['head'])[:8]}` | "
                  f"{'yes' if r['contains_foundation'] else 'no'} | "
                  f"{r['commits_ahead_prod']}/{r['commits_ahead_foundation']} | "
                  f"{r['committed_files']}c/{r['worktree_files']}w | {cat_cell} | {media_cell} | "
                  f"{len(r['tests'])} | {'; '.join(r['defects']) or '-'} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
