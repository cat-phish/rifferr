"""Repo-structure checks for F-DEV-TOOLING.

DEV-TOOLING-2 (all checks pass): ruff runs here because it is fast; pyright and
pytest are verified by running them, locally and in CI.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import rifferr
from rifferr import plugins
from rifferr.schemas import export

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
FRONTEND = REPO / "frontend"
PACKAGE = Path(rifferr.__file__).parent

LAYOUT = [
    "core",
    "engine",
    "tagscript",
    "steps",
    "covers",
    "ai",
    "backends",
    "backends/beets",
    "worker",
    "api",
]


def pyproject() -> dict[str, object]:
    return tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("sub", LAYOUT)
def test_DEV_TOOLING_1_package_layout(sub: str) -> None:
    assert (PACKAGE / sub / "__init__.py").is_file()


def test_DEV_TOOLING_1_backend_base_module_and_python_floor() -> None:
    assert (PACKAGE / "backends" / "base.py").is_file()
    project = pyproject()["project"]
    assert isinstance(project, dict)
    assert project["name"] == "rifferr"
    assert project["requires-python"] == ">=3.12"
    assert (BACKEND / "uv.lock").is_file()


def test_DEV_TOOLING_1_entry_point_group_names_are_fixed() -> None:
    assert plugins.ALL_GROUPS == (
        "rifferr.steps",
        "rifferr.cover_providers",
        "rifferr.ai_providers",
        "rifferr.template_functions",
        "rifferr.backends",  # added by C-BACKEND
        "rifferr.image_resizers",  # added by S-COVERS-RESIZE
        "rifferr.ai_tasks",  # added by C-AI-CORE
    )


def test_DEV_TOOLING_3_pyright_strict_on_pure_layers() -> None:
    tool = pyproject()["tool"]
    assert isinstance(tool, dict)
    cfg = tool["pyright"]
    assert cfg["typeCheckingMode"] == "basic"
    assert sorted(cfg["strict"]) == sorted(
        f"src/rifferr/{layer}" for layer in ("core", "engine", "tagscript")
    )


def package_json() -> dict[str, object]:
    return json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("script", ["dev", "build", "lint", "typecheck", "test", "gen:api"])
def test_DEV_TOOLING_9_frontend_scripts(script: str) -> None:
    scripts = package_json()["scripts"]
    assert isinstance(scripts, dict)
    assert script in scripts


def test_DEV_TOOLING_9_typescript_strict() -> None:
    cfg = json.loads((FRONTEND / "tsconfig.app.json").read_text(encoding="utf-8"))
    assert cfg["compilerOptions"]["strict"] is True


def test_DEV_TOOLING_10_gen_api_uses_openapi_typescript_on_exported_document() -> None:
    scripts = package_json()["scripts"]
    assert isinstance(scripts, dict)
    cmd = str(scripts["gen:api"])
    assert "openapi-typescript" in cmd
    assert "schemas/openapi.json" in cmd
    assert "openapi.json" in export.render()


CI = REPO / ".github" / "workflows" / "ci.yml"


@pytest.mark.parametrize(
    "needle",
    [
        "gitleaks",
        "spec.py lint",
        "ruff format --check",
        "ruff check",
        "pyright",
        "pytest",
        "pnpm lint",
        "pnpm typecheck",
        "pnpm test",
        "schemas.export --check",
    ],
)
def test_DEV_TOOLING_11_ci_runs_every_check(needle: str) -> None:
    assert needle in CI.read_text(encoding="utf-8")


def test_DEV_TOOLING_11_ci_python_matrix() -> None:
    text = CI.read_text(encoding="utf-8")
    assert '"3.12"' in text
    assert '"3.14"' in text
    assert "pull_request" in text
    assert "push" in text


@pytest.mark.parametrize(
    "hook", ["gitleaks", "spec-lint", "ruff-format", "ruff-check", "eslint", "prettier"]
)
def test_DEV_TOOLING_12_pre_commit_hooks(hook: str) -> None:
    text = (REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert f"id: {hook}" in text


@pytest.mark.parametrize(
    ("row", "error"),
    [
        ("[F-EXAMPLE](features/F-OTHER.md) | M2", "wrong link for F-EXAMPLE"),
        ("[F-EXAMPLE](features/F-EXAMPLE.md) | M1", "milestone mismatch for F-EXAMPLE"),
        ("[F-DELETED](features/F-OTHER.md) | M2", "no spec file for F-DELETED"),
    ],
)
def test_DEV_TOOLING_11_spec_lint_rejects_overview_drift(
    tmp_path: Path, row: str, error: str
) -> None:
    script = tmp_path / "scripts" / "spec.py"
    script.parent.mkdir()
    shutil.copyfile(REPO / "scripts" / "spec.py", script)
    shutil.copyfile(REPO / ".workflow.toml", tmp_path / ".workflow.toml")
    specs = tmp_path / "docs" / "specs"
    features = specs / "features"
    features.mkdir(parents=True)
    for spec_id in ("F-EXAMPLE", "F-OTHER"):
        (features / f"{spec_id}.md").write_text(
            f"# {spec_id}: Example\nStatus: Implemented\nMilestone: M2\n"
            "\n## Context\n\n## Behavior\n\n## Interfaces\n\n## Examples\n\n## Extensibility\n"
            "\n## Security & safety\n\n## Non-goals\n\n## Open questions\n\n## Tasks\n",
            encoding="utf-8",
        )
    target, milestone = row.split(" | ")
    (specs / "000-overview.md").write_text(
        "# OVERVIEW: Spec index\nStatus: Draft\nMilestone: M0\n"
        f"| {target} | Example | 8 | {milestone} | Implemented |\n"
        "| [F-OTHER](features/F-OTHER.md) | Other | 8 | M2 | Implemented |\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(script), "lint"], capture_output=True, text=True, check=False
    )

    assert result.returncode == 1
    assert error in result.stderr


def spec_text(
    spec_id: str,
    *,
    status: str = "Implemented",
    milestone: str = "M2",
    behavior: str = "",
    tasks: str = "- [x] done",
) -> str:
    behavior = behavior or f"- {spec_id[2:]}-1: It MUST work."
    return (
        f"# {spec_id}: Example\nStatus: {status}\nMilestone: {milestone}\n"
        f"\n## Context\n\n## Behavior\n{behavior}\n\n## Interfaces\n\n## Examples\n"
        "\n## Extensibility\n\n## Security & safety\n\n## Non-goals\n\n## Open questions\n"
        f"\n## Tasks\n{tasks}\n"
    )


def run_spec_py(root: Path, specs: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    script = root / "scripts" / "spec.py"
    script.parent.mkdir(exist_ok=True)
    shutil.copyfile(REPO / "scripts" / "spec.py", script)
    shutil.copyfile(REPO / ".workflow.toml", root / ".workflow.toml")
    for rel, text in specs.items():
        path = root / "docs" / "specs" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(script), *args], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    ("specs", "error"),
    [
        ({"features/F-A.md": spec_text("F-A", milestone="M9")}, "Milestone 'M9'"),
        (
            {
                "features/F-A.md": spec_text("F-A").replace(
                    "## Examples\n\n## Extensibility", "## Extensibility\n\n## Examples"
                )
            },
            "sections out of order",
        ),
        ({"features/F-A.md": spec_text("F-A") + "\n## Notes\n"}, "unknown sections"),
        (
            {"features/F-A.md": spec_text("F-A"), "core/C-A.md": spec_text("C-A")},
            "behavior prefix A collides",
        ),
        (
            {"features/F-A.md": spec_text("F-A"), "core/C-A.md": spec_text("C-A")},
            "behavior A-1 also defined in",
        ),
        ({"features/F-A.md": spec_text("F-A", tasks="- [ ] todo")}, "1 unticked task"),
        (
            {"features/F-A.md": spec_text("F-A", status="Approved", behavior="None yet.")},
            "requires at least one behavior",
        ),
    ],
)
def test_DEV_TOOLING_11_spec_lint_rejects_template_drift(
    tmp_path: Path, specs: dict[str, str], error: str
) -> None:
    result = run_spec_py(tmp_path, specs, "lint")

    assert result.returncode == 1
    assert error in result.stderr


def test_DEV_TOOLING_11_spec_py_reads_lettered_and_annotated_behaviors(tmp_path: Path) -> None:
    specs = {
        "features/F-A.md": spec_text(
            "F-A",
            behavior="- A-1: one\n- A-1a: lettered\n- A-2 (added 2026-01-01): noted\n"
            "- A-2b (author): both\n- B-1 (amended): changes another spec",
        ),
        "features/F-B.md": spec_text("F-B", behavior="- B-1: original"),
    }

    lint = run_spec_py(tmp_path, specs, "lint")
    assert lint.returncode == 0, lint.stderr
    expected = {"A-1a": "lettered", "a_2": "noted", "A-2b": "both", "B-1": "original"}
    for bid, text in expected.items():
        assert text in run_spec_py(tmp_path, specs, "behavior", bid).stdout


def test_DEV_TOOLING_11_loc_ratchet_passes_with_committed_baseline() -> None:
    baseline = json.loads((REPO / ".loc-baseline.json").read_text(encoding="utf-8"))
    assert "frontend/src/api/schema.d.ts" not in baseline  # generated

    result = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "loc_ratchet.py"), "--root", str(REPO)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout


def test_DEV_TOOLING_11_loc_ratchet_reads_the_cap_from_workflow_toml(tmp_path: Path) -> None:
    (tmp_path / ".workflow.toml").write_text("[ratchet]\nmax_lines = 2\n", encoding="utf-8")
    (tmp_path / "long.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "loc_ratchet.py"), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert "NEW over cap (3 > 2): long.py" in result.stdout


def test_DEV_TOOLING_13_committed_schemas_are_current() -> None:
    assert export.stale(REPO / "schemas", export.render()) == []


def test_DEV_TOOLING_13_stale_detection(tmp_path: Path) -> None:
    files = export.render()
    assert sorted(export.stale(tmp_path, files)) == sorted(files)
    export.write(tmp_path, files)
    assert export.stale(tmp_path, files) == []
    (tmp_path / "openapi.json").write_text("{}", encoding="utf-8")
    (tmp_path / "old.schema.json").write_text("{}", encoding="utf-8")
    assert sorted(export.stale(tmp_path, files)) == ["old.schema.json", "openapi.json"]


@pytest.mark.parametrize("args", [["format", "--check"], ["check"]])
def test_DEV_TOOLING_2_ruff_passes(args: list[str]) -> None:
    ruff = shutil.which("ruff") or str(Path(sys.executable).parent / "ruff")
    result = subprocess.run(
        [ruff, *args, "."], cwd=BACKEND, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_DEV_TOOLING_11_loc_ratchet_update_only_tightens(tmp_path: Path) -> None:
    (tmp_path / ".workflow.toml").write_text("[ratchet]\nmax_lines = 2\n", encoding="utf-8")
    (tmp_path / "long.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\n", encoding="utf-8")
    baseline = tmp_path / ".loc-baseline.json"
    script = [sys.executable, str(REPO / "scripts" / "loc_ratchet.py"), "--root", str(tmp_path)]

    def update(*extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*script, "--update", *extra], capture_output=True, text=True, check=False
        )

    assert update().returncode == 0  # first run records today's debt
    assert json.loads(baseline.read_text(encoding="utf-8")) == {"long.py": 4}

    (tmp_path / "long.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    assert update().returncode == 0  # shrinking tightens the ceiling
    assert json.loads(baseline.read_text(encoding="utf-8")) == {"long.py": 3}

    (tmp_path / "long.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n", encoding="utf-8")
    (tmp_path / "new.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    refused = update()
    assert refused.returncode == 1
    assert "long.py (3 -> 5)" in refused.stdout
    assert "new.py (new -> 3)" in refused.stdout
    assert json.loads(baseline.read_text(encoding="utf-8")) == {"long.py": 3}

    assert update("--allow-grow").returncode == 0
    assert json.loads(baseline.read_text(encoding="utf-8")) == {"long.py": 5, "new.py": 3}
