"""Tests for Markdown table formatting in release/README.md matrix generators.

The pre-commit markdownlint hook enforces MD060 (table-column-style) in compact
mode, which requires one space around each pipe around content and a single
space inside empty cells (``| |``). These tests keep the matrix generators and
release/README.md aligned with MD060 so pre-commit and sync-nightly-matrix do
not conflict, and keep the nightly matrix in release/README.md equal to the
generator output.
"""

import difflib
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import matrix_common as mc  # noqa: E402


def _load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _assert_md060_compact_table(table_lines: list[str]) -> None:
    """Assert every pipe in a Markdown table conforms to MD060 compact style."""
    assert len(table_lines) >= 2
    for line in table_lines:
        assert line.startswith("|") and line.endswith("|"), f"missing outer pipes: {line!r}"
        # Split on cell dividers and check spacing inside each cell.
        raw_cells = line[1:-1].split("|")
        for cell in raw_cells:
            if cell.strip() == "":
                assert cell == " ", f"empty cell must be a single space (| |), got {cell!r} in {line!r}"
            else:
                assert re.fullmatch(r" \S(?:.*\S)? ", cell), (
                    f"cell must have single space padding, got {cell!r} in {line!r}"
                )


def test_format_table_row_compact_spacing():
    assert mc.format_table_row(["Guide", "", "GKE", ""]) == "| Guide | | GKE | |"
    assert mc.format_table_row(["---", "---"]) == "| --- | --- |"


def test_nightly_matrix_generator_satisfies_md060_compact():
    nightly = _load_script("sync_nightly_matrix", "sync-nightly-matrix.py")
    table = nightly.generate_table(mc.discover_workflows())
    _assert_md060_compact_table(table.splitlines())


def test_release_matrix_generator_satisfies_md060_compact():
    release = _load_script("sync_release_matrix", "sync-release-matrix.py")
    section = release.generate_section(mc.discover_workflows(), "v1.0.0", "release-1.0")
    table_lines = [line for line in section.splitlines() if line.startswith("|")]
    _assert_md060_compact_table(table_lines)


def test_release_readme_matrices_are_md060_compact():
    nightly = _load_script("sync_nightly_matrix", "sync-nightly-matrix.py")
    content = mc.read_readme()

    current_nightly = mc.extract_matrix(content, nightly.MATRIX_START, nightly.MATRIX_END)
    assert current_nightly is not None
    _assert_md060_compact_table(current_nightly.strip().splitlines())

    release = _load_script("sync_release_matrix", "sync-release-matrix.py")
    series_list = release.SECTION_RE.findall(content)
    assert series_list, "expected at least one release matrix section in release/README.md"
    for series in series_list:
        start, end = release.series_markers(series)
        section = mc.extract_matrix(content, start, end)
        assert section is not None
        table_lines = [line for line in section.splitlines() if line.startswith("|")]
        _assert_md060_compact_table(table_lines)


def test_release_readme_nightly_matrix_matches_nightly_workflows():
    nightly = _load_script("sync_nightly_matrix", "sync-nightly-matrix.py")
    current = mc.extract_matrix(mc.read_readme(), nightly.MATRIX_START, nightly.MATRIX_END)
    assert current is not None
    expected = nightly.generate_table(mc.discover_workflows())
    diff = "".join(
        difflib.unified_diff(
            current.strip().splitlines(keepends=True),
            expected.strip().splitlines(keepends=True),
            fromfile="release/README.md",
            tofile="generated",
        )
    )
    assert current.strip() == expected.strip(), f"Run: python scripts/sync-nightly-matrix.py --fix\n{diff}"


_ROCM_SGLANG_BADGE = "precise-prefix-cache-routing-rocm-sglang.json"


@pytest.mark.parametrize(
    ("args", "release_team", "want_exit", "want_synced"),
    [
        pytest.param(["--check"], False, 0, False, id="check-without-marker-stays-silent"),
        pytest.param(["--check"], True, 1, False, id="check-with-marker-reports-drift"),
        pytest.param(["--fix"], False, 0, True, id="fix-without-marker-regenerates"),
        pytest.param(["--fix"], True, 0, True, id="fix-with-marker-regenerates"),
    ],
)
def test_sync_nightly_matrix_cli_on_stale_readme(tmp_path, args, release_team, want_exit, want_synced):
    repo = Path(__file__).parents[2]
    (tmp_path / "scripts").mkdir()
    for name in ("matrix_common.py", "sync-nightly-matrix.py"):
        shutil.copy(repo / "scripts" / name, tmp_path / "scripts" / name)
    shutil.copytree(repo / ".github" / "workflows", tmp_path / ".github" / "workflows")
    synced = (repo / "release" / "README.md").read_text(encoding="utf-8")
    badge = next(b for b in re.findall(r"\[!\[[^]]*\]\([^)]*\)\]\([^)]*\)", synced) if _ROCM_SGLANG_BADGE in b)
    stale = synced.replace(f" {badge}", "", 1)
    (tmp_path / "release").mkdir()
    readme = tmp_path / "release" / "README.md"
    readme.write_text(stale, encoding="utf-8")
    if release_team:
        (tmp_path / ".release-team").touch()

    result = subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / "sync-nightly-matrix.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == want_exit, result.stderr
    assert (readme.read_text(encoding="utf-8") == synced) is want_synced
