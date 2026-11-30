#!/usr/bin/env python3
"""Generate EVENTS_EXPANSION_STATUS.md for the central coordinator.

Uses the integration registry plus local branch/worktree scans and
`git ls-remote` (heads and pull refs) so it keeps working when the
GitHub REST API is rate-limited. It never merges or pushes anything.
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

KNOWN_DEFECTS: dict[str, list[str]] = {
    "memory_quiz": [
        "payout must be blocked unless conceal_status == done",
        "hidden-symbol count must be dynamic, not fixed",
        "attempt_shaped is too broad for the activity gate",
        "slowmode label must be Russian-localized, not Kazakh 'Баяу режим'",
        "must verify actual answer-reveal time, not only configured timestamps",
        "phase recovery must be proven on real PostgreSQL, not only pure functions",
        "conceal-edit races/failures need engine-level handling",
        "default style weights must be 80% alnum / 20% emoji (currently 60/40)",
    ],
}

STATUS_ORDER = [
    "NOT_STARTED", "IN_PROGRESS", "WAITING_FOUNDATION", "REVIEW",
    "NEEDS_FIX", "READY", "INTEGRATED", "VERIFIED",
]


def sh(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], text=True, capture_output=True)
    return proc.stdout if proc.returncode == 0 else ""


def remote_heads(repo: Path) -> dict[str, str]:
    out = sh(repo, "ls-remote", "--heads", "origin")
    heads: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[len("refs/heads/"):]] = sha.strip()
    return heads


def remote_pull_refs(repo: Path) -> tuple[dict[str, int], dict[int, str]]:
    out = sh(repo, "ls-remote", "origin", "refs/pull/*/head")
    sha_to_pr: dict[str, int] = {}
    pr_to_sha: dict[int, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        ref = ref.strip()
        if not ref.startswith("refs/pull/") or not ref.endswith("/head"):
            continue
        try:
            num = int(ref.split("/")[2])
        except Exception:
            continue
        sha = sha.strip()
        sha_to_pr[sha] = num
        pr_to_sha[num] = sha
    return sha_to_pr, pr_to_sha


def remote_snapshot(repo: Path, reg: dict[str, Any]) -> dict[str, Any]:
    heads = remote_heads(repo)
    sha_to_pr, pr_to_sha = remote_pull_refs(repo)
    expected = {g["expected_branch"]: g["game_id"] for g in reg["games"]}
    expected[reg.get("integration_branch") or "integration/events-expansion"] = "integration"
    expected[reg.get("coordination_branch") or "coordination/events-expansion"] = "coordination"
    expected[reg.get("foundation_branch") or "feat/events-expansion-foundation"] = "foundation"
    for name, gid in (reg.get("audit_branches") or {}).items():
        expected[gid] = f"audit/{name}"
    published: dict[str, Any] = {}
    for branch, gid in expected.items():
        sha = heads.get(branch)
        if not sha:
            continue
        published[branch] = {
            "id": gid,
            "sha": sha,
            "pr": sha_to_pr.get(sha),
        }
    return {
        "heads": published,
        "pull_refs": {str(k): v for k, v in sorted(pr_to_sha.items())},
        "note": "PR numbers inferred from refs/pull/*/head when head SHA matches a published branch.",
    }


def classify_list(game: dict[str, Any], paths: list[str]) -> tuple[list[str], list[str]]:
    shared: list[str] = []
    unknown: list[str] = []
    for p in paths:
        kind = ei.classify_change(game, p)
        if kind == "shared":
            shared.append(p)
        elif kind == "unknown":
            unknown.append(p)
    return shared, unknown


def defect_list(game: dict[str, Any], scan: dict[str, Any],
                pr: int | None, contract_present: bool) -> list[str]:
    defects = list(KNOWN_DEFECTS.get(game["game_id"], []))
    committed_shared, committed_unknown = classify_list(
        game, scan.get("committed_files") or [])
    wt_shared, wt_unknown = classify_list(
        game, scan.get("worktree_files") or [])
    if committed_shared or committed_unknown:
        bad = (committed_shared + committed_unknown)[:8]
        defects.append("committed files outside contract: " + ", ".join(bad))
    if wt_shared or wt_unknown:
        bad = (wt_shared + wt_unknown)[:8]
        defects.append("uncommitted files outside contract: " + ", ".join(bad))
    if not scan.get("spec_present"):
        defects.append(f"missing {game['spec_path']}")
    elif not contract_present:
        defects.append("requires foundation contract files "
                       "(services/event_types/spec.py, registry.py); "
                       "local tests fail with ImportError until foundation is merged")
    cat = scan.get("catalog") or {}
    if cat.get("required") and not cat.get("present"):
        defects.append(f"missing {game.get('catalog_path')}")
    elif cat.get("present") and cat.get("entries") is None:
        defects.append(f"invalid catalog JSON: {game.get('catalog_path')}")
    if game.get("media_required") and not scan.get("media_dir_present"):
        defects.append(f"missing media manifest under {game.get('media_dir')}")
    if not scan.get("tests"):
        defects.append("missing " + (game.get("test_glob") or "tests"))
    return defects


def readiness(scan: dict[str, Any]) -> tuple[str, str, str]:
    cat = scan.get("catalog") or {}
    if scan.get("spec_present") and scan.get("tests"):
        mechanics = "ready"
    elif scan.get("spec_present") or scan.get("tests"):
        mechanics = "partial"
    else:
        mechanics = "missing"
    if cat.get("required"):
        if cat.get("present") and cat.get("entries"):
            content = "ready"
        elif cat.get("present"):
            content = "partial"
        else:
            content = "missing"
    else:
        content = "generator" if scan.get("spec_present") else "missing"
    return mechanics, content, ""


def coordinator_status(scan: dict[str, Any], game: dict[str, Any],
                       foundation: dict[str, Any], defects: list[str],
                       pr: int | None) -> str:
    reg_status = scan.get("registry", {}).get("integration_status")
    if reg_status == "integrated":
        return "INTEGRATED"
    if reg_status == "verified":
        return "VERIFIED"
    committed_bad = bool(classify_list(game, scan.get("committed_files") or [])[0]
                         or classify_list(game, scan.get("committed_files") or [])[1])
    core_ready = (scan.get("spec_present")
                  and (not (scan.get("catalog") or {}).get("required")
                       or ((scan.get("catalog") or {}).get("present")
                           and (scan.get("catalog") or {}).get("entries")))
                  and bool(scan.get("tests"))
                  and (not game.get("media_required") or scan.get("media_dir_present")))
    generic_defects = [
        d for d in defects
        if not d.startswith("uncommitted files")
        and not d.startswith("requires foundation contract")
    ]
    if KNOWN_DEFECTS.get(game["game_id"]) or committed_bad or (
            core_ready and generic_defects):
        return "NEEDS_FIX"
    if core_ready and not foundation.get("approved"):
        return "WAITING_FOUNDATION"
    if pr:
        return "REVIEW"
    if scan.get("branch_exists") or scan.get("changed_files") or scan.get("worktree"):
        return "IN_PROGRESS"
    return "NOT_STARTED"


def fmt_list(items: list[str], limit: int = 4) -> str:
    if not items:
        return "-"
    shown = items[:limit]
    suffix = f" (+{len(items) - limit})" if len(items) > limit else ""
    return "; ".join(shown) + suffix


def build_status_doc(repo: Path, reg: dict[str, Any],
                     remote: dict[str, Any]) -> str:
    result = ei.scan_all(repo, reg)
    foundation = result["foundation"]
    games_by_id = {g["game_id"]: g for g in reg["games"]}
    published = remote.get("heads") or {}
    rows: list[str] = []
    details: list[str] = []
    counts = {s: 0 for s in STATUS_ORDER}
    for scan in result["games"]:
        game = games_by_id[scan["game_id"]]
        pub = published.get(game["expected_branch"]) or {}
        pr = pub.get("pr")
        remote_sha = pub.get("sha")
        head = scan.get("head_sha") or remote_sha or "-"
        wt = Path(scan["worktree"]) if scan.get("worktree") else None
        contract_present = all(
            ei.path_exists(repo, scan.get("head_sha"), p, wt)
            for p in ("services/event_types/spec.py",
                      "services/event_types/registry.py")
        )
        defects = defect_list(game, scan, pr, contract_present)
        status = coordinator_status(scan, game, foundation, defects, pr)
        counts[status] = counts.get(status, 0) + 1
        mechanics, content, _ = readiness(scan)
        cat = scan.get("catalog") or {}
        content_cell = content
        if cat.get("required") and cat.get("present") and cat.get("entries") is not None:
            content_cell += f" ({cat.get('entries')})"
        foundation_cell = (
            "pending_contract" if status == "WAITING_FOUNDATION"
            else "approved" if foundation.get("approved") and status == "READY"
            else "partial"
        )
        tests_cell = "present" if scan.get("tests") else "missing"
        audit_cell = f"content={scan['registry'].get('content_audit')},runtime={scan['registry'].get('runtime_audit')}"
        pr_cell = f"#{pr}" if pr else ("published" if remote_sha else "-")
        rows.append(
            f"| {game.get('session')} | `{game['game_id']}` | {game.get('title')} | "
            f"`{game['expected_branch']}` | {pr_cell} / `{str(head)[:8]}` | "
            f"{mechanics} | {content_cell} | {foundation_cell} | {tests_cell} | "
            f"{audit_cell} | {fmt_list(defects)} | **{status}** |"
        )
        if defects:
            details.append(f"### {game.get('session')} · `{game['game_id']}` — {game.get('title')}")
            details.append("")
            for d in defects:
                details.append(f"- {d}")
            details.append("")
    lines = [
        "# Spontaneous Events Expansion — central status",
        "",
        "Coordinator: Devin Session 24. This file is the single progress registry;",
        "GitHub branches/pull refs are the source of truth for published work.",
        "",
        "## Foundation",
        "",
        f"- branch: `{foundation.get('branch')}`",
        f"- HEAD: `{foundation.get('head_sha') or 'missing'}`",
        f"- approved SHA: `{foundation.get('approved_sha') or 'PENDING'}`",
        f"- contract files ready on branch: `{foundation.get('contract_ready_on_branch')}`",
        f"- approved: `{foundation.get('approved')}`",
        "",
        "Foundation contract files expected: " + ", ".join(
            f"`{p}`" for p in ei.FOUNDATION_REQUIRED_PATHS) + ".",
        "",
        "## Status counts",
        "",
        "| status | count |", "|---|---:|",
    ]
    for s in STATUS_ORDER:
        lines.append(f"| {s} | {counts.get(s, 0)} |")
    lines += [
        "",
        "## Event registry",
        "",
        "| Agent | game_id | Event | Branch | PR / HEAD | Mechanics | Content | Foundation | Tests | Audit | Defects | Status |",
        "|---:|---|---|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        "## Defect log",
        "",
        *(details or ["- no defects recorded yet", ""]),
        "## Remote snapshot",
        "",
        "```json",
        json.dumps(remote, ensure_ascii=False, indent=2)[:20000],
        "```",
        "",
        "## Merge gate (unchanged)",
        "",
        "- approved immutable Foundation SHA from agent 00",
        "- 12 legacy IDs + 5 legacy disabled types unchanged",
        "- 23 new IDs unique, disabled by default until rollout",
        "- no shared-file changes inside game PRs",
        "- content audit PASS and runtime audit PASS on exact PR HEAD",
        "- real PostgreSQL tests and green CI on integration HEAD",
        "- isolated staging Discord smoke; no production deploy/payments",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--registry", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--print", action="store_true")
    args = ap.parse_args(argv)
    repo = args.repo.resolve()
    reg_path = (args.registry or repo / ei.DEFAULT_REGISTRY).resolve()
    reg = ei.load_registry(reg_path)
    errors = ei.validate_registry(reg)
    if errors:
        for e in errors:
            print(f"registry error: {e}", file=sys.stderr)
        return 2
    remote = remote_snapshot(repo, reg)
    doc = build_status_doc(repo, reg, remote)
    out = args.out or (repo / "docs" / "coordination" / "EVENTS_EXPANSION_STATUS.md")
    if args.print:
        print(doc)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(doc, encoding="utf-8")
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
