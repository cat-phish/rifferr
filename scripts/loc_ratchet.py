#!/usr/bin/env python3
"""File-size ratchet check to stop god-file creep.

Checks source files against a line-count cap (default: 600 lines). Files listed
in an optional allowlist (grandfathered debt) are allowed up to their recorded
line count and fail if they grow further.

`--update` rewrites the baseline but only ever tightens it: it refuses to raise
a recorded ceiling or add a new over-cap file unless `--allow-grow` is given.

The cap comes from `[ratchet].max_lines` in `.workflow.toml` unless
`--max-lines` is given. `[ratchet].generated` lists generated files to skip,
as paths relative to the root.

Usage:
    python3 scripts/loc_ratchet.py [--max-lines 600] [--baseline .loc-baseline.json]
                                   [--update [--allow-grow]]
"""

from __future__ import annotations

import argparse
import json
import tomllib
from pathlib import Path

SOURCE_EXTS = {".py", ".ts", ".tsx", ".js", ".jsx", ".vue"}
SKIP_DIRS = {
    ".git",
    ".claude",  # agent worktrees are copies of the repo
    "node_modules",
    "dist",
    "build",
    ".venv",
    "venv",
    "__pycache__",
    ".plans",
    "coverage",
    "test-results",
    "drizzle",
    "migrations",
}


def iter_sources(root: Path, generated: set[str]) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in SOURCE_EXTS:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        name = path.name.lower()
        if path.relative_to(root).as_posix() in generated:
            continue
        if ".test." in name or ".spec." in name or name.startswith("test_"):
            continue
        if "tests" in path.relative_to(root).parts or "e2e" in path.relative_to(root).parts:
            continue
        files.append(path)
    return sorted(files)


def line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8", errors="replace").splitlines())


def ratchet_config(root: Path) -> dict:
    config = root / ".workflow.toml"
    if not config.is_file():
        return {}
    with config.open("rb") as f:
        return tomllib.load(f).get("ratchet", {})


def main() -> int:
    parser = argparse.ArgumentParser(description="Enforce a line-count ratchet on source files.")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--max-lines", type=int, default=None)
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument(
        "--update", action="store_true", help="Write current over-cap files to baseline."
    )
    parser.add_argument(
        "--allow-grow",
        action="store_true",
        help="With --update, also raise ceilings and add new over-cap files.",
    )
    args = parser.parse_args()

    root = args.root.resolve()
    baseline_path = args.baseline or (root / ".loc-baseline.json")
    config = ratchet_config(root)
    if args.max_lines is None:
        args.max_lines = config.get("max_lines", 600)

    over: dict[str, int] = {}
    for p in iter_sources(root, set(config.get("generated", []))):
        n = line_count(p)
        if n > args.max_lines:
            over[str(p.relative_to(root))] = n

    baseline: dict[str, int] = {}
    if baseline_path.is_file():
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))

    if args.update:
        grown = [
            f"{rel} ({baseline.get(rel, 'new')} -> {n})"
            for rel, n in sorted(over.items())
            if n > baseline.get(rel, args.max_lines)
        ]
        # A first --update (no baseline file yet) records today's debt as-is.
        if grown and baseline_path.is_file() and not args.allow_grow:
            print("Refusing to raise the baseline (pass --allow-grow to accept):")
            for line in grown:
                print(f"  {line}")
            return 1
        baseline_path.write_text(
            json.dumps(over, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(f"Wrote {len(over)} grandfathered files to {baseline_path}")
        return 0

    errors: list[str] = []
    for rel, n in over.items():
        if rel not in baseline:
            errors.append(f"NEW over cap ({n} > {args.max_lines}): {rel}")
        elif n > baseline[rel]:
            errors.append(f"GREW past baseline ({n} > {baseline[rel]}): {rel}")

    if errors:
        print("LOC ratchet failed (split the file or update baseline deliberately):")
        for e in errors:
            print(f"  - {e}")
        return 1

    shrinks = [
        f"{rel} ({baseline[rel]} -> {over.get(rel, f'<={args.max_lines}')})"
        for rel in baseline
        if over.get(rel, 0) < baseline[rel]
    ]
    print(f"OK: {len(over)} grandfathered file(s), 0 new/grown violations (cap={args.max_lines}).")
    if shrinks:
        print("Shrunk files (you can tighten .loc-baseline.json with --update):")
        for s in shrinks[:10]:
            print(f"  - {s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
