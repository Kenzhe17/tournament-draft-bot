#!/usr/bin/env python3
"""Integration registry/scanner for the 23 new spontaneous events.

Read-only tooling for Devin Session 24. It never merges branches and never
touches production. It scans local branches/worktrees, validates the
integration registry, classifies owned vs shared file changes, and can
optionally query GitHub for PR/check-run status.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Iterable

LEGACY_GAME_IDS = (
    "speed", "raffle", "chests", "quick_math", "minority", "dice",
    "growing", "word", "last_click", "guess_number", "krokodil",
    "history_kz",
)
INPUT_MODES = {
    "chat_first_correct",
    "private_guess",
    "button_choice",
    "timed_phases",
    "serial_moves",
}
CONTENT_KINDS = {"catalog", "procedural", "catalog+generator"}
DEFAULT_REGISTRY = Path("docs/events_integration/registry.json")
FOUNDATION_REQUIRED_PATHS = (
    "docs/EVENT_EXTENSION_CONTRACT.md",
    "services/event_types/spec.py",
    "services/event_types/registry.py",
)
SHARED_PREFIXES = (
    "cogs/",
    "content/",
    "services/",
    "storage/",
    "control_center/",
    "tests/",
    "docs/",
    "tools/",
    "panel/",
    "dashboard/",
    "views/",
    "utils/",
    "models/",
    "games/",
)
SHARED_FILES = {
    "bot.py", "config.py", "Dockerfile", "requirements.txt",
    "requirements-dev.txt", "docs/SPONTANEOUS_EVENTS.md",
    "tools/events_integration.py",
}


def load_registry(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("registry must be a JSON object")
    return data


def validate_registry(reg: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    games = reg.get("games")
    if not isinstance(games, list):
        return ["games must be a list"]
    expected = reg.get("expected_totals") or {}
    if expected.get("new_games") != len(games):
        errors.append("expected_totals.new_games does not match games")
    if len(games) != 23:
        errors.append(f"expected 23 games, got {len(games)}")
    ids = [g.get("game_id") for g in games if isinstance(g, dict)]
    if len(ids) != len(set(ids)):
        errors.append("duplicate game_id")
    branches = [g.get("expected_branch") for g in games if isinstance(g, dict)]
    if len(branches) != len(set(branches)):
        errors.append("duplicate expected_branch")
    for g in games:
        if not isinstance(g, dict):
            errors.append("game entry must be an object")
            continue
        gid = g.get("game_id")
        tag = gid or f"session {g.get('session')}"
        if not isinstance(gid, str) or not re.match(r"^[a-z][a-z0-9_]{1,40}$", gid):
            errors.append(f"{tag}: bad game_id")
        elif gid in LEGACY_GAME_IDS:
            errors.append(f"{tag}: reserved legacy id")
        if g.get("input_mode") not in INPUT_MODES:
            errors.append(f"{tag}: bad input_mode {g.get('input_mode')!r}")
        if g.get("content_kind") not in CONTENT_KINDS:
            errors.append(f"{tag}: bad content_kind {g.get('content_kind')!r}")
        if not isinstance(g.get("duration_s"), (int, float)) or g.get("duration_s", 0) <= 0:
            errors.append(f"{tag}: bad duration_s")
        branch = g.get("expected_branch")
        if not isinstance(branch, str) or not branch.startswith("feat/event-"):
            errors.append(f"{tag}: expected_branch must start with feat/event-")
        for key in ("spec_path", "test_glob"):
            val = g.get(key)
            if not isinstance(val, str) or not val:
                errors.append(f"{tag}: missing {key}")
        cat = g.get("catalog_path")
        if g.get("content_kind") != "procedural" and not cat:
            errors.append(f"{tag}: catalog_path required")
        if g.get("media_required") and not g.get("media_dir"):
            errors.append(f"{tag}: media_dir required")
        for path_key in ("spec_path", "catalog_path", "media_dir"):
            val = g.get(path_key)
            if val and (".." in Path(val).parts or Path(val).is_absolute()):
                errors.append(f"{tag}: unsafe {path_key} {val!r}")
    return errors


def git(repo: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def git_out(repo: Path, *args: str) -> str:
    proc = git(repo, *args)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "git failed")
    return proc.stdout


def rev_parse(repo: Path, ref: str) -> str | None:
    proc = git(repo, "rev-parse", "--verify", ref)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def branch_exists(repo: Path, branch: str) -> bool:
    return rev_parse(repo, f"refs/heads/{branch}") is not None


def parse_worktrees(repo: Path) -> dict[str, dict[str, str]]:
    out = git_out(repo, "worktree", "list", "--porcelain")
    result: dict[str, dict[str, str]] = {}
    current: dict[str, str] = {}
    for line in out.splitlines() + [""]:
        if not line:
            if current.get("worktree"):
                result[current["worktree"]] = current
            current = {}
            continue
        key, _, val = line.partition(" ")
        if key == "branch" and val.startswith("refs/heads/"):
            current["branch"] = val[len("refs/heads/"):]
        elif key in {"worktree", "HEAD", "detached"}:
            current[key] = val if val else "true"
    return result


def worktree_for_branch(repo: Path, branch: str) -> Path | None:
    for wt in parse_worktrees(repo).values():
        if wt.get("branch") == branch:
            path = wt.get("worktree")
            return Path(path) if path else None
    return None


def merge_base(repo: Path, a: str, b: str) -> str | None:
    proc = git(repo, "merge-base", a, b)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def diff_names(repo: Path, base: str, branch: str) -> list[str]:
    proc = git(repo, "diff", "--name-only", f"{base}...{branch}")
    if proc.returncode != 0:
        return []
    return [line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]


def worktree_changes(path: Path) -> list[str]:
    if not path or not (path / ".git").exists():
        return []
    proc = subprocess.run(
        ["git", "-C", str(path), "status", "--porcelain=v1", "-uall"],
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        return []
    files: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        item = line[3:].strip()
        if " -> " in item:
            item = item.split(" -> ", 1)[1]
        item = item.strip('"').replace("\\", "/")
        if item:
            files.append(item)
    return files


def path_exists(repo: Path, ref: str | None, path: str, worktree: Path | None) -> bool:
    if worktree is not None and (worktree / path).exists():
        return True
    if ref:
        proc = git(repo, "cat-file", "-e", f"{ref}:{path}")
        return proc.returncode == 0
    return False


def read_text(repo: Path, ref: str | None, path: str,
              worktree: Path | None) -> str | None:
    if worktree is not None:
        local = worktree / path
        if local.exists():
            return local.read_text(encoding="utf-8", errors="replace")
    if ref:
        proc = git(repo, "show", f"{ref}:{path}")
        if proc.returncode == 0:
            return proc.stdout
    return None


def matching_files(repo: Path, ref: str | None, worktree: Path | None,
                   pattern: str) -> list[str]:
    pat = pattern.replace("\\", "/")
    if worktree is not None:
        base = worktree / "tests"
        if base.exists():
            return sorted(
                p.relative_to(worktree).as_posix()
                for p in base.rglob("*.py")
                if fnmatch.fnmatch(p.relative_to(worktree).as_posix(), pat)
            )
    if ref:
        proc = git(repo, "ls-tree", "-r", "--name-only", ref)
        if proc.returncode == 0:
            return sorted(
                line.strip().replace("\\", "/")
                for line in proc.stdout.splitlines()
                if fnmatch.fnmatch(line.strip().replace("\\", "/"), pat)
            )
    return []


def owned_path(game: dict[str, Any], path: str) -> bool:
    gid = game["game_id"]
    norm = path.replace("\\", "/")
    if norm == game.get("spec_path"):
        return True
    if norm == game.get("catalog_path"):
        return True
    media_dir = game.get("media_dir")
    if media_dir and (norm == media_dir or norm.startswith(media_dir.rstrip("/") + "/")):
        return True
    test_pat = game.get("test_glob") or f"tests/test_event_{gid}*.py"
    return fnmatch.fnmatch(norm, test_pat)


def classify_change(game: dict[str, Any], path: str) -> str:
    norm = path.replace("\\", "/")
    if owned_path(game, norm):
        return "owned"
    if norm in SHARED_FILES or norm.startswith(SHARED_PREFIXES):
        return "shared"
    return "unknown"


def catalog_summary(repo: Path, game: dict[str, Any], ref: str | None,
                    worktree: Path | None) -> dict[str, Any]:
    cat = game.get("catalog_path")
    if not cat:
        return {"required": False, "present": False, "entries": None}
    text = read_text(repo, ref, cat, worktree)
    if text is None:
        return {"required": True, "present": False, "entries": None}
    try:
        data = json.loads(text)
    except Exception as exc:
        return {"required": True, "present": True, "entries": None,
                "error": f"invalid json: {exc}"}
    entries = data.get("entries") if isinstance(data, dict) else None
    count = len(entries) if isinstance(entries, list) else None
    difficulties: dict[str, int] = {}
    if isinstance(entries, list):
        for e in entries:
            if isinstance(e, dict):
                d = str(e.get("difficulty") or "unknown")
                difficulties[d] = difficulties.get(d, 0) + 1
    return {"required": True, "present": True, "entries": count,
            "difficulties": difficulties}


def commit_has_file(repo: Path, sha: str, path: str) -> bool:
    proc = git(repo, "cat-file", "-e", f"{sha}:{path}")
    return proc.returncode == 0


def foundation_status(repo: Path, reg: dict[str, Any]) -> dict[str, Any]:
    branch = reg.get("foundation_branch") or "feat/events-expansion-foundation"
    head = rev_parse(repo, f"refs/heads/{branch}") if branch_exists(repo, branch) else None
    approved = reg.get("foundation_sha")
    target = approved or head
    files = {}
    if target:
        files = {p: commit_has_file(repo, target, p) for p in FOUNDATION_REQUIRED_PATHS}
    return {
        "branch": branch,
        "head_sha": head,
        "approved_sha": approved,
        "required_files": files,
        "approved": bool(approved and head and approved == head and all(files.values())),
        "contract_ready_on_branch": bool(head and all(files.values())),
    }


def scan_game(repo: Path, game: dict[str, Any], reg: dict[str, Any]) -> dict[str, Any]:
    branch = game["expected_branch"]
    exists = branch_exists(repo, branch)
    head = rev_parse(repo, f"refs/heads/{branch}") if exists else None
    wt = worktree_for_branch(repo, branch)
    base_ref = reg.get("production_base") or "origin/feat/classic-riz3-cv2"
    foundation_sha = reg.get("foundation_sha")
    diff_base = None
    if exists and head:
        diff_base = merge_base(repo, foundation_sha or base_ref, head)
        if diff_base is None:
            diff_base = merge_base(repo, base_ref, head)
    committed = diff_names(repo, diff_base, branch) if diff_base and head else []
    wt_changes = worktree_changes(wt) if wt else []
    changed = sorted(set(committed + wt_changes))
    classes = {p: classify_change(game, p) for p in changed}
    owned = sorted(p for p, c in classes.items() if c == "owned")
    shared = sorted(p for p, c in classes.items() if c == "shared")
    unknown = sorted(p for p, c in classes.items() if c == "unknown")
    ref = head if exists else None
    spec_present = path_exists(repo, ref, game["spec_path"], wt)
    cat = catalog_summary(repo, game, ref, wt)
    tests = matching_files(repo, ref, wt, game.get("test_glob") or f"tests/test_event_{game['game_id']}*.py")
    media_dir = game.get("media_dir")
    media_present = bool(media_dir and path_exists(repo, ref, media_dir + "/manifest.json", wt))
    return {
        "game_id": game["game_id"],
        "session": game.get("session"),
        "expected_branch": branch,
        "branch_exists": exists,
        "head_sha": head,
        "worktree": str(wt) if wt else None,
        "diff_base": diff_base,
        "committed_files": committed,
        "worktree_files": wt_changes,
        "changed_files": changed,
        "owned_files": owned,
        "shared_files": shared,
        "unknown_files": unknown,
        "spec_present": spec_present,
        "catalog": cat,
        "tests": tests,
        "media_dir_present": media_present,
        "registry": {k: game.get(k) for k in (
            "title", "category", "duration_s", "input_mode", "content_kind",
            "media_required", "content_target", "pr", "content_audit",
            "runtime_audit", "integration_status", "blockers")},
    }


def game_status(scan: dict[str, Any], foundation: dict[str, Any]) -> tuple[str, list[str]]:
    blockers: list[str] = []
    reg = scan["registry"]
    if not scan["branch_exists"]:
        blockers.append("branch missing")
    if not scan["spec_present"]:
        blockers.append("spec missing")
    cat = scan["catalog"]
    if cat.get("required") and not cat.get("present"):
        blockers.append("catalog missing")
    elif cat.get("present") and cat.get("entries") is None:
        blockers.append("catalog invalid")
    if reg.get("media_required") and not scan["media_dir_present"]:
        blockers.append("media manifest missing")
    if not scan["tests"]:
        blockers.append("tests missing")
    if scan["shared_files"]:
        blockers.append("shared files changed: " + ", ".join(scan["shared_files"][:5]))
    if scan["unknown_files"]:
        blockers.append("unexpected files changed: " + ", ".join(scan["unknown_files"][:5]))
    if reg.get("content_audit") != "pass":
        blockers.append("content audit pending")
    if reg.get("runtime_audit") != "pass":
        blockers.append("runtime audit pending")
    if not reg.get("pr"):
        blockers.append("PR missing")
    if blockers:
        return "blocked", blockers
    if not foundation.get("approved"):
        return "pending_foundation", []
    return "ready_to_merge", []


def github_repo_slug(repo: Path) -> str | None:
    proc = git(repo, "remote", "get-url", "origin")
    if proc.returncode != 0:
        return None
    url = proc.stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else None


def github_api(path: str) -> Any:
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": "devin-events-integration"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ls_remote(repo: Path, *args: str) -> str:
    proc = git(repo, "ls-remote", *args)
    return proc.stdout if proc.returncode == 0 else ""


def remote_status_git(repo: Path, reg: dict[str, Any],
                      include_ci: bool = False,
                      api_error: str | None = None) -> dict[str, Any]:
    """Fallback remote scan via git ls-remote when the REST API is limited."""
    heads: dict[str, str] = {}
    for line in _ls_remote(repo, "--heads", "origin").splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[len("refs/heads/"):]] = sha.strip()
    sha_to_pr: dict[str, int] = {}
    for line in _ls_remote(repo, "origin", "refs/pull/*/head").splitlines():
        sha, _, ref = line.partition("\t")
        ref = ref.strip()
        if ref.startswith("refs/pull/") and ref.endswith("/head"):
            try:
                sha_to_pr[sha.strip()] = int(ref.split("/")[2])
            except Exception:
                continue
    expected = {g["expected_branch"]: g["game_id"] for g in reg["games"]}
    expected[reg.get("integration_branch") or "integration/events-expansion"] = "integration"
    expected[reg.get("coordination_branch") or "coordination/events-expansion"] = "coordination"
    expected[reg.get("foundation_branch") or "feat/events-expansion-foundation"] = "foundation"
    for name, branch in (reg.get("audit_branches") or {}).items():
        expected[branch] = f"audit/{name}"
    found: dict[str, Any] = {}
    for branch, gid in expected.items():
        sha = heads.get(branch)
        if not sha:
            continue
        pr = sha_to_pr.get(sha)
        item = {
            "number": pr,
            "state": "unknown" if pr else "not_published",
            "title": None,
            "head_sha": sha,
            "base_ref": None,
            "html_url": None,
            "source": "git-ls-remote",
            "id": gid,
        }
        if include_ci:
            item["check_runs_error"] = "GitHub API unavailable; CI status pending"
        found[branch] = item
    return {
        "repo": github_repo_slug(repo) or "git-ls-remote",
        "pull_requests": found,
        "api_error": api_error,
        "note": "Fallback via git ls-remote; PR numbers inferred from refs/pull/*/head SHA matches.",
    }


def remote_status(repo: Path, reg: dict[str, Any],
                  include_ci: bool = False) -> dict[str, Any]:
    slug = github_repo_slug(repo)
    if not slug:
        return {"error": "origin is not a GitHub repo"}
    try:
        pulls = github_api(f"/repos/{slug}/pulls?state=all&per_page=100")
    except Exception as exc:
        return remote_status_git(repo, reg, include_ci=include_ci,
                                 api_error=str(exc))
    expected = {g["expected_branch"]: g["game_id"] for g in reg["games"]}
    expected[reg.get("integration_branch") or "integration/events-expansion"] = "integration"
    expected[reg.get("coordination_branch") or "coordination/events-expansion"] = "coordination"
    found: dict[str, Any] = {}
    for pr in pulls if isinstance(pulls, list) else []:
        head_ref = (pr.get("head") or {}).get("ref")
        if head_ref in expected:
            item = {
                "number": pr.get("number"),
                "state": pr.get("state"),
                "title": pr.get("title"),
                "head_sha": (pr.get("head") or {}).get("sha"),
                "base_ref": (pr.get("base") or {}).get("ref"),
                "html_url": pr.get("html_url"),
            }
            if include_ci and item["head_sha"]:
                try:
                    checks = github_api(
                        f"/repos/{slug}/commits/{item['head_sha']}/check-runs?per_page=100")
                    runs = checks.get("check_runs", []) if isinstance(checks, dict) else []
                    item["check_runs"] = [
                        {"name": r.get("name"), "status": r.get("status"),
                         "conclusion": r.get("conclusion")}
                        for r in runs[:20]
                    ]
                except Exception as exc:
                    item["check_runs_error"] = str(exc)
            found[head_ref] = item
    return {"repo": slug, "pull_requests": found}


def render_markdown(reg: dict[str, Any], foundation: dict[str, Any],
                    scans: list[dict[str, Any]],
                    remote: dict[str, Any] | None = None) -> str:
    lines = [
        "# Events Expansion — integration matrix",
        "",
        f"- integration branch: `{reg.get('integration_branch')}`",
        f"- production base: `{reg.get('production_base')}`",
        f"- foundation branch: `{foundation.get('branch')}`",
        f"- foundation approved SHA: `{foundation.get('approved_sha') or 'PENDING'}`",
        f"- foundation branch HEAD: `{foundation.get('head_sha') or 'missing'}`",
        f"- contract ready on foundation branch: `{foundation.get('contract_ready_on_branch')}`",
        "",
        "Statuses are conservative: a game is `ready_to_merge` only when the",
        "approved foundation SHA exists, owned files/spec/catalog/tests are",
        "present, no shared files are changed, and both audits are `pass`.",
        "",
        "| # | game_id | branch | HEAD | spec | catalog | tests | content audit | runtime audit | PR | status | blockers |",
        "|---:|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for scan in scans:
        r = scan["registry"]
        cat = scan["catalog"]
        cat_cell = "n/a" if not cat.get("required") else (
            f"{cat.get('entries')} entries" if cat.get("present") else "missing")
        status, blockers = game_status(scan, foundation)
        pr = r.get("pr") or "-"
        if remote and remote.get("pull_requests"):
            remote_pr = remote["pull_requests"].get(scan["expected_branch"])
            if remote_pr:
                pr = f"#{remote_pr.get('number')} {remote_pr.get('state')}"
        lines.append(
            f"| {scan.get('session')} | `{scan['game_id']}` | "
            f"`{scan['expected_branch']}` | `{(scan.get('head_sha') or '-')[:8]}` | "
            f"{'yes' if scan['spec_present'] else 'no'} | {cat_cell} | "
            f"{len(scan['tests'])} | {r.get('content_audit')} | "
            f"{r.get('runtime_audit')} | {pr} | `{status}` | "
            f"{'; '.join(blockers) or '-'} |"
        )
    lines += [
        "",
        "## Required checks before any merge",
        "",
        "- approved immutable Foundation SHA from agent 00 handoff",
        "- 12 legacy event IDs and five legacy disabled types unchanged",
        "- 23 new IDs unique, disabled by default until runtime rollout",
        "- no shared-file changes inside game PRs except coordinator-approved foundation",
        "- content audit PASS and runtime audit PASS for exact PR HEAD",
        "- real PostgreSQL tests, CI green on exact integration HEAD",
        "- isolated staging Discord smoke test; no production deploy/payments",
        "",
    ]
    if remote is not None:
        lines += ["## Remote PR snapshot", "", "```json", json.dumps(remote, ensure_ascii=False, indent=2)[:12000], "```", ""]
    return "\n".join(lines)


def scan_all(repo: Path, reg: dict[str, Any]) -> dict[str, Any]:
    foundation = foundation_status(repo, reg)
    scans = [scan_game(repo, g, reg) for g in reg["games"]]
    return {"registry": reg, "foundation": foundation, "games": scans}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--registry", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--markdown", action="store_true")
    ap.add_argument("--remote", action="store_true", help="query GitHub PR/check status")
    ap.add_argument("--remote-ci", action="store_true", help="with --remote, include check runs")
    ap.add_argument("--check", action="store_true", help="validate registry and local consistency")
    ap.add_argument("--write-docs", action="store_true", help="write docs/EVENTS_INTEGRATION.md")
    ap.add_argument("--strict", action="store_true", help="fail unless every game is ready_to_merge")
    args = ap.parse_args(argv)

    repo = args.repo.resolve()
    reg_path = (args.registry or repo / DEFAULT_REGISTRY).resolve()
    try:
        reg = load_registry(reg_path)
    except Exception as exc:
        print(f"registry error: {exc}", file=sys.stderr)
        return 2
    errors = validate_registry(reg)
    if errors:
        print("registry validation failed:", file=sys.stderr)
        for e in errors:
            print(f"- {e}", file=sys.stderr)
        return 2
    result = scan_all(repo, reg)
    remote = remote_status(repo, reg, include_ci=args.remote_ci) if args.remote else None
    markdown = render_markdown(reg, result["foundation"], result["games"], remote)
    if args.write_docs:
        docs_path = repo / "docs" / "EVENTS_INTEGRATION.md"
        docs_path.parent.mkdir(parents=True, exist_ok=True)
        docs_path.write_text(markdown, encoding="utf-8")
        print(f"wrote {docs_path}", file=sys.stderr)
    if args.json:
        print(json.dumps({**result, "remote": remote}, ensure_ascii=False, indent=2))
    else:
        print(markdown)
    if args.check:
        # Local consistency: no duplicate effective branches is already
        # validated; additionally ensure the integration branch itself is
        # not one of the game branches.
        integration = reg.get("integration_branch")
        if integration in {g["expected_branch"] for g in reg["games"]}:
            print("integration branch collides with a game branch", file=sys.stderr)
            return 2
    if args.strict:
        foundation = result["foundation"]
        not_ready = []
        for scan in result["games"]:
            status, _ = game_status(scan, foundation)
            if status != "ready_to_merge":
                not_ready.append(scan["game_id"])
        if not foundation.get("approved") or not_ready:
            print("strict check failed", file=sys.stderr)
            if not foundation.get("approved"):
                print("- foundation SHA not approved", file=sys.stderr)
            for gid in not_ready:
                print(f"- {gid} not ready", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
