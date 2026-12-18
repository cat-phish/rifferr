#!/usr/bin/env python3
"""Spec and backlog lookup/linter for the unified dev-workflow.

Stdlib only (Python 3.11+). Reads optional `.workflow.toml` at the repo root so
the same script works across every project layout.

Commands:
    spec.py list [--status S] [--milestone M]
    spec.py show <SPEC-ID> [--section NAME]
    spec.py behavior <BEHAVIOR-ID>
    spec.py tests [<SPEC-ID>]
    spec.py backlog [--tag T] [--section S] [--priority P]
    spec.py lint
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_CATEGORIES = {"core": "C", "steps": "S", "features": "F"}
DEFAULT_SECTIONS = (
    "Context",
    "Behavior",
    "Interfaces",
    "Examples",
    "Extensibility",
    "Security & safety",
    "Non-goals",
    "Open questions",
    "Tasks",
)
DEFAULT_TEST_DIRS = (
    "backend/tests",
    "worker/tests",
    "shared/tests",
    "frontend/src",
    "frontend/e2e",
    "test",
    "tests",
)
DEFAULT_STATUSES = ("Draft", "Approved", "Implemented", "Verified")
BACKLOG_TAGS = ("idea", "bug", "debt", "question")
BACKLOG_SECTIONS = ("Ideas", "Issues", "Tech debt", "Questions", "Done")
# The priority tag is optional; an entry without one counts as medium.
BACKLOG_PRIORITIES = ("high", "medium", "low")

BACKLOG_RE = re.compile(
    r"^- (?P<id>B-\d{3,})\s+\[(?P<tag>[a-z]+)\]\s+(?:\[(?P<priority>[a-z]+)\]\s+)?"
    r"\((?P<date>\d{4}-\d{2}-\d{2}), from (?P<source>[^)]+)\)\s+(?P<summary>\S.*)$"
)
TITLE_RE = re.compile(r"^# (?P<id>[A-Z0-9][A-Z0-9-]*): (?P<title>.+)$")
FIELD_RE = re.compile(r"^(?P<key>Status|Milestone): *(?P<value>.*)$")
SECTION_RE = re.compile(r"^## (?P<name>.+?)\s*$")
# "ID-1:", "ID-1a:" and "ID-1 (added ...):"
BEHAVIOR_RE = re.compile(
    r"^\s*(?:[-*]|\d+\.)?\s*\**(?P<id>[A-Z][A-Z0-9-]*-\d+[a-z]?)\**(?P<note>\s+\([^)]*\))?\**:"
)
OVERVIEW_ROW_RE = re.compile(
    r"^\|\s*(?:\[(?P<lid>[A-Z0-9-]+)\]\((?P<link>[^)]+)\)|(?P<pid>[A-Z][A-Z0-9]*-[A-Z0-9-]+))\s*\|"
    r"\s*(?P<title>[^|]+)\|\s*[^|]*\|\s*(?P<milestone>[^|]*)\|\s*(?P<status>[^|]+)\|"
)


@dataclass
class Config:
    specs_dir: Path
    backlog_file: Path
    test_dirs: list[Path]
    categories: dict[str, str]
    sections: tuple[str, ...]
    statuses: tuple[str, ...]
    milestones: tuple[str, ...]
    overview_file: str = "000-overview.md"
    check_overview: bool = True
    strict: bool = False


def load_config() -> Config:
    raw: dict = {}
    wf_toml = ROOT / ".workflow.toml"
    if wf_toml.is_file():
        with wf_toml.open("rb") as f:
            raw = tomllib.load(f)
    spec_cfg = raw.get("specs", {})
    specs_rel = spec_cfg.get("dir", "docs/specs")
    backlog_rel = spec_cfg.get("backlog", "BACKLOG.md")
    test_rels = spec_cfg.get("test_dirs", list(DEFAULT_TEST_DIRS))
    categories = spec_cfg.get("categories", DEFAULT_CATEGORIES)
    sections = tuple(spec_cfg.get("sections", DEFAULT_SECTIONS))
    statuses = tuple(spec_cfg.get("statuses", DEFAULT_STATUSES))
    milestones = tuple(spec_cfg.get("milestones", ()))
    check_overview = bool(spec_cfg.get("check_overview", True))
    return Config(
        specs_dir=ROOT / specs_rel,
        backlog_file=ROOT / backlog_rel,
        test_dirs=[ROOT / rel for rel in test_rels],
        categories=dict(categories),
        sections=sections,
        statuses=statuses,
        milestones=milestones,
        check_overview=check_overview,
        strict=bool(spec_cfg.get("strict", False)),
    )


@dataclass
class Spec:
    path: Path
    id: str = ""
    title: str = ""
    status: str = ""
    milestone: str = ""
    sections: dict[str, list[str]] = field(default_factory=dict)
    section_order: list[str] = field(default_factory=list)
    behaviors: dict[str, str] = field(default_factory=dict)
    behavior_lines: list[tuple[int, str]] = field(default_factory=list)
    # Annotated lines about another spec's behavior, e.g. "API-13 (amend): ..."
    amendments: dict[str, str] = field(default_factory=dict)

    @property
    def rel(self) -> str:
        return str(self.path.relative_to(ROOT))

    @property
    def behavior_prefix(self) -> str:
        return re.sub(r"^[A-Z]-", "", self.id)


def parse_spec(path: Path) -> Spec:
    spec = Spec(path=path)
    current: str | None = None
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not spec.id and (m := TITLE_RE.match(line)):
            spec.id, spec.title = m["id"], m["title"].strip()
            continue
        if current is None and (m := FIELD_RE.match(line)):
            setattr(spec, m["key"].lower(), m["value"].strip())
            continue
        if m := SECTION_RE.match(line):
            current = m["name"]
            spec.section_order.append(current)
            spec.sections[current] = []
            continue
        if current is not None:
            spec.sections[current].append(line)
            if current == "Behavior" and (m := BEHAVIOR_RE.match(line)):
                if m["note"] and not m["id"].startswith(spec.behavior_prefix + "-"):
                    spec.amendments.setdefault(m["id"], line.strip())
                else:
                    spec.behavior_lines.append((lineno, m["id"]))
                    spec.behaviors.setdefault(m["id"], line.strip())
    return spec


def load_all(cfg: Config) -> list[Spec]:
    if not cfg.specs_dir.is_dir():
        return []
    paths = sorted(p for p in cfg.specs_dir.rglob("*.md") if p.name != "_template.md")
    return [parse_spec(p) for p in paths]


def find_spec(specs: list[Spec], spec_id: str) -> Spec:
    for s in specs:
        if s.id.upper() == spec_id.upper():
            return s
    sys.exit(f"spec not found: {spec_id}")


def cmd_list(cfg: Config, args: argparse.Namespace) -> int:
    for s in load_all(cfg):
        if args.status and s.status != args.status:
            continue
        if args.milestone and s.milestone != args.milestone:
            continue
        print(f"{s.id:<22} {s.status:<12} {s.milestone:<6} {s.rel}  {s.title}")
    return 0


def cmd_show(cfg: Config, args: argparse.Namespace) -> int:
    s = find_spec(load_all(cfg), args.id)
    if not args.section:
        print(s.path.read_text(encoding="utf-8"), end="")
        return 0
    want = args.section.lower()
    for name, lines in s.sections.items():
        if name.lower().startswith(want):
            print(f"# {s.id} — {name}  ({s.rel})")
            print("\n".join(lines).strip())
            return 0
    sys.exit(f"{s.id}: no section matching {args.section!r}; have {s.section_order}")


def cmd_behavior(cfg: Config, args: argparse.Namespace) -> int:
    want = args.id.upper().replace("_", "-")
    specs = load_all(cfg)
    # The owning spec's definition wins over another spec's amendment of it.
    for s, lines in [(s, s.behaviors) for s in specs] + [(s, s.amendments) for s in specs]:
        for bid, text in lines.items():
            if bid.upper() == want:
                print(f"{s.rel}: {text}")
                return 0
    sys.exit(f"behavior not found: {args.id}")


def test_text(cfg: Config) -> str:
    chunks: list[str] = []
    for base in cfg.test_dirs:
        if base.is_dir():
            for p in base.rglob("*"):
                if p.suffix in {".py", ".ts", ".tsx", ".js", ".mjs"} and p.is_file():
                    chunks.append(p.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


def cmd_tests(cfg: Config, args: argparse.Namespace) -> int:
    specs = load_all(cfg)
    if args.id:
        specs = [find_spec(specs, args.id)]
    corpus = test_text(cfg)
    missing = 0
    for s in specs:
        for bid in {**s.amendments, **s.behaviors}:
            token = bid.replace("-", "_")
            ok = re.search(rf"\b\w*{re.escape(token)}(?!\d)", corpus) is not None
            if not ok:
                missing += 1
            print(f"{'ok     ' if ok else 'MISSING'} {bid:<24} {s.rel}")
    return 1 if missing else 0


@dataclass
class BacklogEntry:
    lineno: int
    section: str
    id: str
    tag: str
    date: str
    source: str
    summary: str
    priority: str


def parse_backlog(cfg: Config, errors: list[str] | None = None) -> list[BacklogEntry]:
    entries: list[BacklogEntry] = []
    if not cfg.backlog_file.is_file():
        return entries
    rel = str(cfg.backlog_file.relative_to(ROOT))
    section = ""
    for lineno, line in enumerate(cfg.backlog_file.read_text(encoding="utf-8").splitlines(), 1):
        if m := SECTION_RE.match(line):
            section = m["name"]
            continue
        if section not in BACKLOG_SECTIONS or not line.startswith("- "):
            continue
        m = BACKLOG_RE.match(line)
        if m is None:
            if errors is not None:
                errors.append(f"{rel}:{lineno}: malformed entry: {line[:60]!r}")
            continue
        entries.append(
            BacklogEntry(
                lineno, section, m["id"], m["tag"], m["date"], m["source"], m["summary"],
                m["priority"] or "medium",
            )
        )
    return entries


def lint_backlog(cfg: Config, errors: list[str]) -> int:
    entries = parse_backlog(cfg, errors)
    rel = str(cfg.backlog_file.relative_to(ROOT))
    seen: dict[str, int] = {}
    for e in entries:
        if e.tag not in BACKLOG_TAGS:
            errors.append(f"{rel}:{e.lineno}: {e.id} tag [{e.tag}] not in {BACKLOG_TAGS}")
        if e.priority not in BACKLOG_PRIORITIES:
            errors.append(f"{rel}:{e.lineno}: {e.id} priority [{e.priority}] not in {BACKLOG_PRIORITIES}")
        if e.id in seen:
            errors.append(f"{rel}:{e.lineno}: duplicate {e.id} (first at line {seen[e.id]})")
        seen[e.id] = e.lineno
    return len(entries)


def cmd_backlog(cfg: Config, args: argparse.Namespace) -> int:
    for e in parse_backlog(cfg):
        if args.tag and e.tag != args.tag:
            continue
        if args.section and e.section.lower() != args.section.lower():
            continue
        if args.priority and e.priority != args.priority:
            continue
        print(f"{e.id}  {e.tag:<8} {e.priority:<6} {e.section:<10} {e.summary}")
    return 0


def lint_spec(cfg: Config, s: Spec, errors: list[str]) -> None:
    def err(msg: str) -> None:
        errors.append(f"{s.rel}: {msg}")

    if not s.id:
        err("first heading must be '# <ID>: Title'")
        return
    if s.status not in cfg.statuses:
        err(f"Status {s.status!r} not in {cfg.statuses}")
    if cfg.milestones and s.milestone not in cfg.milestones:
        err(f"Milestone {s.milestone!r} not in {cfg.milestones}")
    if s.path.name == cfg.overview_file:
        return

    category = s.path.parent.name
    expected_prefix = cfg.categories.get(category)
    if expected_prefix is None or s.path.parent.parent != cfg.specs_dir:
        err(f"spec must live in {cfg.specs_dir.relative_to(ROOT)}/{{{','.join(cfg.categories)}}}/")
    elif not s.id.startswith(f"{expected_prefix}-"):
        err(f"ID {s.id!r} must start with {expected_prefix}- for {category}/")

    if s.path.stem != s.id:
        err(f"filename stem {s.path.stem!r} != heading ID {s.id!r}")

    missing = [sec for sec in cfg.sections if sec not in s.sections]
    if missing:
        err(f"missing required sections: {missing}")
    known = [sec for sec in s.section_order if sec in cfg.sections]
    if cfg.strict and known != [sec for sec in cfg.sections if sec in known]:
        err(f"sections out of order: {known}")
    unknown = [sec for sec in s.section_order if sec not in cfg.sections]
    if cfg.strict and unknown:
        err(f"unknown sections: {unknown} (allowed: {list(cfg.sections)})")

    seen_behaviors: set[str] = set()
    prefix = s.behavior_prefix + "-"
    for lineno, bid in s.behavior_lines:
        if bid in seen_behaviors:
            err(f"line {lineno}: duplicate behavior ID {bid}")
        seen_behaviors.add(bid)
        if not bid.startswith(prefix):
            err(f"line {lineno}: behavior ID {bid} should start with {prefix}")

    if cfg.strict and s.status in ("Approved", "Implemented", "Verified") and not s.behavior_lines:
        err(f"Status {s.status} requires at least one behavior")
    if cfg.strict and s.status in ("Implemented", "Verified"):
        open_tasks = [ln for ln in s.sections.get("Tasks", []) if ln.lstrip().startswith("- [ ]")]
        if open_tasks:
            err(f"Status {s.status} but {len(open_tasks)} unticked task(s)")


def lint_overview(cfg: Config, specs: list[Spec], errors: list[str]) -> None:
    overview_path = cfg.specs_dir / cfg.overview_file
    if not overview_path.is_file():
        return
    rel = str(overview_path.relative_to(ROOT))
    real_specs = {s.id: s for s in specs if s.path.name != cfg.overview_file and s.id}
    indexed: dict[str, tuple[int, str, str, str | None]] = {}

    for lineno, line in enumerate(overview_path.read_text(encoding="utf-8").splitlines(), 1):
        m = OVERVIEW_ROW_RE.match(line.strip())
        if not m:
            continue
        sid = (m["lid"] or m["pid"]).strip()
        status = m["status"].strip()
        milestone = m["milestone"].strip()
        link = m["link"]
        if sid in indexed:
            errors.append(
                f"{rel}:{lineno}: duplicate overview row for {sid} "
                f"(first at line {indexed[sid][0]})"
            )
            continue
        indexed[sid] = (lineno, status, milestone, link)
        if link:
            spec = real_specs.get(sid)
            if spec is None:
                errors.append(f"{rel}:{lineno}: no spec file for {sid} (linked to {link})")
            elif (overview_path.parent / link).resolve() != spec.path.resolve():
                errors.append(
                    f"{rel}:{lineno}: wrong link for {sid} -> {link} (expected {spec.rel})"
                )
        elif sid not in real_specs and status != "Planned":
            errors.append(f"{rel}:{lineno}: no spec file for {sid}")

    for sid, s in sorted(real_specs.items()):
        if sid not in indexed:
            errors.append(f"{rel}: missing row for spec {sid} ({s.rel})")
            continue
        lineno, row_status, row_milestone, link = indexed[sid]
        if not link:
            errors.append(
                f"{rel}:{lineno}: spec {sid} exists ({s.rel}) but overview row has no link"
            )
        if row_status != s.status:
            errors.append(
                f"{rel}:{lineno}: status mismatch for {sid} "
                f"(overview={row_status!r}, spec={s.status!r})"
            )
        if s.milestone and row_milestone != s.milestone:
            errors.append(
                f"{rel}:{lineno}: milestone mismatch for {sid} "
                f"(overview={row_milestone!r}, spec={s.milestone!r})"
            )


ROADMAP_ITEM_RE = re.compile(
    r"^- \[(?P<box>[ xX])\] (?P<ids>[A-Z]-[A-Z0-9-]+(?:,\s*[A-Z]-[A-Z0-9-]+)*)\b"
)


def lint_roadmap(cfg: Config, specs: list[Spec], errors: list[str]) -> None:
    roadmap_path = ROOT / "docs" / "roadmap.md"
    if not roadmap_path.is_file():
        return
    rel = str(roadmap_path.relative_to(ROOT))
    real_specs = {s.id: s for s in specs if s.path.name != cfg.overview_file and s.id}
    done_statuses = ("Implemented", "Verified")
    for lineno, line in enumerate(roadmap_path.read_text(encoding="utf-8").splitlines(), 1):
        m = ROADMAP_ITEM_RE.match(line.strip())
        if not m:
            continue
        ids = [part.strip() for part in m["ids"].split(",")]
        known = [real_specs[sid] for sid in ids if sid in real_specs]
        if len(known) != len(ids):
            continue
        ticked = m["box"].lower() == "x"
        all_done = all(s.status in done_statuses for s in known)
        if all_done and not ticked:
            errors.append(
                f"{rel}:{lineno}: {', '.join(ids)} is Implemented/Verified but unticked in roadmap"
            )
        elif ticked and not all_done:
            pending = [f"{s.id} ({s.status})" for s in known if s.status not in done_statuses]
            errors.append(f"{rel}:{lineno}: ticked in roadmap but still {', '.join(pending)}")


def cmd_lint(cfg: Config, _args: argparse.Namespace) -> int:
    errors: list[str] = []
    specs = load_all(cfg)
    seen_ids: dict[str, str] = {}
    seen_prefixes: dict[str, str] = {}
    seen_behaviors: dict[str, str] = {}
    for s in specs:
        lint_spec(cfg, s, errors)
        if s.id:
            if s.id in seen_ids:
                errors.append(f"{s.rel}: duplicate spec ID {s.id} (also in {seen_ids[s.id]})")
            seen_ids[s.id] = s.rel
        if s.id and s.path.name != cfg.overview_file:
            other = seen_prefixes.setdefault(s.behavior_prefix, s.rel)
            if other != s.rel:
                errors.append(f"{s.rel}: behavior prefix {s.behavior_prefix} collides with {other}")
        for bid in s.behaviors:
            other = seen_behaviors.setdefault(bid, s.rel)
            if other != s.rel:
                errors.append(f"{s.rel}: behavior {bid} also defined in {other}")
    if cfg.check_overview and specs:
        lint_overview(cfg, specs, errors)
    if specs:
        lint_roadmap(cfg, specs, errors)
    backlog_count = lint_backlog(cfg, errors)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"OK: {len(specs)} spec file(s), {backlog_count} backlog entry(ies) checked.")
    return 0


def main() -> int:
    cfg = load_config()
    parser = argparse.ArgumentParser(description="Spec and backlog helper.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List specs")
    p_list.add_argument("--status")
    p_list.add_argument("--milestone")
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="Show a spec or one section")
    p_show.add_argument("id")
    p_show.add_argument("-s", "--section")
    p_show.set_defaults(func=cmd_show)

    p_beh = sub.add_parser("behavior", help="Show one behavior line")
    p_beh.add_argument("id")
    p_beh.set_defaults(func=cmd_behavior)

    p_tests = sub.add_parser("tests", help="Check behavior IDs referenced in tests")
    p_tests.add_argument("id", nargs="?")
    p_tests.set_defaults(func=cmd_tests)

    p_bl = sub.add_parser("backlog", help="List backlog entries")
    p_bl.add_argument("--tag")
    p_bl.add_argument("--section")
    p_bl.add_argument("--priority", choices=BACKLOG_PRIORITIES)
    p_bl.set_defaults(func=cmd_backlog)

    p_lint = sub.add_parser("lint", help="Lint specs, overview index, and backlog")
    p_lint.set_defaults(func=cmd_lint)

    args = parser.parse_args()
    return args.func(cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
