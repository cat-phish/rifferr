#!/usr/bin/env python3
"""F-PACKAGING release build: frontend → rifferr/web, license lists, wheel and sdist.

    python3 scripts/build_release.py [--version 1.2.3]
        [--frontend-dist DIR --frontend-licenses FILE]   # frontend built elsewhere (Docker)

PACKAGING-1, -2, -5, -6. Fails when the frontend build, the bundled copy or a license list
is missing, or a dependency's license isn't on the AGPL-compatible list.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
BACKEND = ROOT / "backend"
WEB = BACKEND / "src" / "rifferr" / "web"
PY_LICENSES = BACKEND / "src" / "rifferr" / "LICENSES.md"
DIST = BACKEND / "dist"

# AGPL-3.0-or-later compatible (CLAUDE.md "License"). Matched as substrings of the
# declared license, case-insensitively; anything else fails the build for a human to check.
COMPATIBLE = (
    "mit",
    "bsd",
    "apache",
    "isc",
    "psf",
    "python-2.0",
    "python software foundation",
    "mpl-2.0",
    "mozilla public license 2.0",
    "lgpl",
    "gpl-2.0-or-later",
    "gpl-3.0-or-later",
    "gplv2+",
    "gplv3+",
    "agpl-3.0",
    "0bsd",
    "unlicense",
    "cc0",
    "zlib",
    "blueoak",
    "hpnd",
    "cc-by-4.0",
)

# Python dependencies' licenses as rifferr's metadata can't read them (old metadata without a
# license field). Checked by hand; keep the date.
KNOWN: dict[str, str] = {}


def run(*cmd: str, cwd: Path) -> str:
    print("+", " ".join(cmd), file=sys.stderr)
    return subprocess.run(cmd, cwd=cwd, check=True, text=True, stdout=subprocess.PIPE).stdout


def compatible(license_: str) -> bool:
    low = license_.lower()
    return any(c in low for c in COMPATIBLE)


def build_frontend() -> tuple[Path, str]:
    """``pnpm build``; the dist folder and ``pnpm licenses list --prod --json``."""
    run("pnpm", "install", "--frozen-lockfile", cwd=FRONTEND)
    run("pnpm", "build", cwd=FRONTEND)
    return FRONTEND / "dist", run("pnpm", "licenses", "list", "--prod", "--json", cwd=FRONTEND)


def bundle_frontend(dist: Path) -> None:
    if not (dist / "index.html").is_file():
        sys.exit(f"no frontend build in {dist}")
    shutil.rmtree(WEB, ignore_errors=True)
    shutil.copytree(dist, WEB)


def frontend_licenses(raw: str) -> list[str]:
    """``rifferr/web/licenses.txt`` from pnpm's license JSON; returns problems."""
    data: dict[str, list[dict[str, object]]] = json.loads(raw)
    lines, bad = [], []
    for license_, pkgs in sorted(data.items()):
        for pkg in pkgs:
            versions = pkg.get("versions") or [pkg.get("version", "")]
            lines.append(f"{pkg['name']} {', '.join(map(str, versions))}: {license_}")
            if not compatible(license_):
                bad.append(f"frontend: {pkg['name']}: {license_}")
    (WEB / "licenses.txt").write_text("\n".join(sorted(lines)) + "\n")
    return bad


PY_LIST = """
import importlib.metadata as m, json, sys
out = []
for name in sys.argv[1:]:
    try:
        md = m.metadata(name)
    except m.PackageNotFoundError:  # another platform's dependency (colorama, pywin32-ctypes)
        continue
    lic = md.get("License-Expression") or ""
    if not lic:
        classifiers = [c.split(" :: ")[-1] for c in md.get_all("Classifier") or []
                       if c.startswith("License ::")]
        lic = "; ".join(classifiers) or (md.get("License") or "").splitlines()[0:1]
        lic = lic if isinstance(lic, str) else "".join(lic)
    out.append([md["Name"], md["Version"], lic])
print(json.dumps(out))
"""


def python_licenses() -> list[str]:
    """``rifferr/LICENSES.md`` for the runtime dependencies with every extra; returns
    problems."""
    export = run(
        "uv", "export", "--frozen", "--no-dev", "--all-extras", "--no-hashes",
        "--no-emit-project", "--no-header", "--no-annotate", cwd=BACKEND,
    )  # fmt: skip
    names = [
        line.split("==")[0].split(";")[0].strip()
        for line in export.splitlines()
        if line and not line.startswith(("#", " ", "-"))
    ]
    run("uv", "sync", "--frozen", "--all-extras", cwd=BACKEND)
    rows = json.loads(run("uv", "run", "--frozen", "python", "-c", PY_LIST, *names, cwd=BACKEND))
    lines = [
        "# Third-party Python packages",
        "",
        "| Package | Version | License |",
        "|---|---|---|",
    ]
    bad = []
    for name, version, license_ in sorted(rows, key=lambda r: r[0].lower()):
        license_ = license_ or KNOWN.get(name.lower(), "")
        lines.append(f"| {name} | {version} | {license_ or 'UNKNOWN'} |")
        if not compatible(license_):
            bad.append(f"python: {name} {version}: {license_ or 'UNKNOWN'}")
    PY_LICENSES.write_text("\n".join(lines) + "\n")
    return bad


def check_artifacts() -> None:
    """PACKAGING-2: the wheel and the sdist both carry the frontend and the license lists."""
    wheels, sdists = list(DIST.glob("rifferr-*.whl")), list(DIST.glob("rifferr-*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        sys.exit(f"expected one wheel and one sdist in {DIST}")
    want = ("rifferr/web/index.html", "rifferr/web/licenses.txt", "rifferr/LICENSES.md")
    names = set(zipfile.ZipFile(wheels[0]).namelist())
    with tarfile.open(sdists[0]) as tar:
        snames = {n.split("/", 1)[1] for n in tar.getnames() if "/" in n}
    for w in want:
        if w not in names:
            sys.exit(f"{wheels[0].name} lacks {w}")
        if f"src/{w}" not in snames:
            sys.exit(f"{sdists[0].name} lacks src/{w}")
    print(f"ok: {wheels[0].name}, {sdists[0].name}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", help="set the package version first (the release tag)")
    ap.add_argument("--frontend-dist", type=Path, help="a frontend build made elsewhere")
    ap.add_argument(
        "--frontend-licenses", type=Path, help="with --frontend-dist: its pnpm licenses JSON"
    )
    args = ap.parse_args()
    if args.version:
        run("uv", "version", "--frozen", args.version.removeprefix("v"), cwd=BACKEND)
    if args.frontend_dist:
        if not args.frontend_licenses:
            sys.exit("--frontend-dist needs --frontend-licenses")
        dist, raw = args.frontend_dist, args.frontend_licenses.read_text()
    else:
        dist, raw = build_frontend()
    bundle_frontend(dist)
    bad = frontend_licenses(raw) + python_licenses()
    if bad:
        sys.exit("licenses not known to be AGPL-compatible:\n  " + "\n  ".join(bad))
    shutil.rmtree(DIST, ignore_errors=True)
    run("uv", "build", "--out-dir", str(DIST), cwd=BACKEND)
    check_artifacts()


if __name__ == "__main__":
    main()
