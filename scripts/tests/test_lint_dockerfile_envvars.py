"""Regression tests for Dockerfile stage variable tracking."""

import importlib.util
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).parents[1] / "lint-dockerfile-envvars.py"
SPEC = importlib.util.spec_from_file_location("lint_dockerfile_envvars", MODULE_PATH)
assert SPEC and SPEC.loader
lint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lint)


def test_child_stage_inherits_base_arg_and_env(tmp_path):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check.sh").write_text(
        "#!/bin/sh\n"
        "# Required environment variables:\n"
        "# - INHERITED_ARG: declared by the base stage\n"
        "# - INHERITED_ENV: declared by the base stage\n"
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM ubuntu:22.04 AS base\n"
        "ARG INHERITED_ARG=value\n"
        "ENV INHERITED_ENV=value\n"
        "FROM base AS build\n"
        "RUN /tmp/check.sh\n"
    )

    ok, errors = lint.lint_dockerfile(dockerfile, scripts_dir)

    assert ok, errors


def test_multiline_run_detects_script_on_continuation_line(tmp_path):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check.sh").write_text(
        "#!/bin/sh\n"
        "# Required environment variables:\n"
        "# - REQUIRED_VAR: must be declared in the Dockerfile\n"
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM ubuntu:22.04 AS build\n"
        "RUN echo preparing && \\\n"
        "    /tmp/check.sh\n"
    )

    ok, errors = lint.lint_dockerfile(dockerfile, scripts_dir)

    assert not ok
    assert len(errors) == 1
    assert f"{dockerfile}:2:" in errors[0]
    assert "REQUIRED_VAR (not declared as ARG or ENV)" in errors[0]


@pytest.mark.parametrize(
    "arg_line",
    [
        pytest.param("ARG FIRST_VAR SECOND_VAR", id="bare-names"),
        pytest.param("ARG FIRST_VAR=1 SECOND_VAR=2", id="with-defaults"),
        pytest.param("ARG FIRST_VAR SECOND_VAR=2", id="mixed"),
        pytest.param('ARG FIRST_VAR="x y" SECOND_VAR', id="name-after-quoted-default"),
        pytest.param('ARG SECOND_VAR FIRST_VAR="a#b"', id="hash-in-quoted-default"),
        pytest.param("ARG FIRST_VAR \\\n    SECOND_VAR", id="line-continuation"),
        pytest.param('ARG FIRST_VAR="a#b" SECOND_VAR', id="name-after-hash-in-quoted-default"),
    ],
)
def test_multi_name_arg_declares_every_name(tmp_path, arg_line):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check.sh").write_text(
        "#!/bin/sh\n"
        "# Required environment variables:\n"
        "# - FIRST_VAR: declared by the multi-name ARG\n"
        "# - SECOND_VAR: declared by the multi-name ARG\n"
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM ubuntu:22.04 AS build\n"
        f"{arg_line}\n"
        "RUN /tmp/check.sh\n"
    )

    ok, errors = lint.lint_dockerfile(dockerfile, scripts_dir)

    assert ok, errors


def test_stage_name_split_by_continuation_matches_its_run(tmp_path):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check.sh").write_text(
        "#!/bin/sh\n"
        "# Required environment variables:\n"
        "# - FIRST_VAR: declared in the stage\n"
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM ubuntu:22.04 AS bui\\\n"
        "ld\n"
        "ARG FIRST_VAR\n"
        "RUN /tmp/check.sh\n"
    )

    ok, errors = lint.lint_dockerfile(dockerfile, scripts_dir)

    assert ok, errors


@pytest.mark.parametrize(
    "line",
    [
        pytest.param('ARG FIRST_VAR="x SECOND_VAR y"', id="quoted-default-with-spaces"),
        pytest.param('ARG FIRST_VAR="x SECOND_VAR # y"', id="quoted-default-with-hash"),
        pytest.param("ARGUMENT SECOND_VAR", id="keyword-prefix"),
        pytest.param('ARG "SECOND_VAR"=1', id="double-quoted-name"),
        pytest.param("ARG 'SECOND_VAR'=1", id="single-quoted-name"),
        pytest.param('ARG FIRST_VAR=1 "SECOND_VAR"', id="double-quoted-bare-name"),
        pytest.param("ARG FIRST_VAR=x\\\nSECOND_VAR", id="continuation-without-space"),
        pytest.param("ARG FIRST_VAR=1 SECOND_VAR#x=1", id="hash-inside-name"),
    ],
)
def test_arg_line_does_not_declare_non_names(tmp_path, line):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check.sh").write_text(
        "#!/bin/sh\n"
        "# Required environment variables:\n"
        "# - SECOND_VAR: must be declared in the Dockerfile\n"
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM ubuntu:22.04 AS build\n"
        f"{line}\n"
        "RUN /tmp/check.sh\n"
    )

    ok, errors = lint.lint_dockerfile(dockerfile, scripts_dir)

    assert not ok
    assert len(errors) == 1
    assert "SECOND_VAR (not declared as ARG or ENV)" in errors[0]
