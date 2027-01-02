"""Tests for workflow display-name parsing in sync-slack-channels.py.

GitHub Actions reads `name:` as YAML, so quotes and a trailing comment are not
part of the name. The generated `workflow_run` list has to use the same value.
"""

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS_DIR = Path(__file__).parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync = _load_script("sync_slack_channels", "sync-slack-channels.py")

_BODY = """on: workflow_dispatch
jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - name: Nested step name
        run: echo hi
"""


@pytest.mark.parametrize(
    ("name_line", "expected"),
    [
        pytest.param("name: Foo Bar\n", "Foo Bar", id="plain"),
        pytest.param('name: "Foo Bar"\n', "Foo Bar", id="double-quoted"),
        pytest.param("name: 'Foo Bar'\n", "Foo Bar", id="single-quoted"),
        pytest.param("name: Foo Bar  # comment\n", "Foo Bar", id="trailing-comment"),
        pytest.param('name: "Nightly - A: B"\n', "Nightly - A: B", id="quoted-colon"),
        pytest.param("", None, id="no-top-level-name"),
        pytest.param("name: on\n", "on", id="yaml11-bool-word"),
        pytest.param("name: 0777\n", "0777", id="yaml11-octal"),
        pytest.param("name: 1:30\n", "1:30", id="yaml11-sexagesimal"),
    ],
)
def test_workflow_display_name_matches_github_actions(tmp_path, name_line, expected):
    wf = tmp_path / "wf.yaml"
    wf.write_text(name_line + _BODY, encoding="utf-8")
    assert sync.workflow_display_name(wf) == expected


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("", id="empty-file"),
        pytest.param("- a\n- b\n", id="top-level-list"),
        pytest.param("name:\n" + _BODY, id="empty-name"),
        pytest.param("name: [a]\n" + _BODY, id="list-name"),
    ],
)
def test_workflow_display_name_none_when_github_has_no_name(tmp_path, content):
    wf = tmp_path / "wf.yaml"
    wf.write_text(content, encoding="utf-8")
    assert sync.workflow_display_name(wf) is None


@pytest.mark.parametrize("name_line", ['name: ""\n', ""], ids=["empty-name", "no-name"])
def test_discovery_rejects_nightly_without_name(tmp_path, monkeypatch, name_line):
    (tmp_path / "nightly-a.yaml").write_text("name: A\n" + _BODY, encoding="utf-8")
    monkeypatch.setattr(sync.mc, "WORKFLOWS_DIR", tmp_path)
    assert sync.discover_nightly_names() == {"nightly-a.yaml": "A"}

    (tmp_path / "nightly-new.yaml").write_text(name_line + _BODY, encoding="utf-8")
    with pytest.raises(SystemExit, match="nightly-new.yaml has no usable top-level 'name:'"):
        sync.discover_nightly_names()


def test_workflow_display_name_raises_on_malformed_yaml(tmp_path):
    wf = tmp_path / "wf.yaml"
    wf.write_text("name: [unterminated\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        sync.workflow_display_name(wf)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param('Say "hi"', id="double-quote"),
        pytest.param("back\\slash", id="backslash"),
        pytest.param("Nightly - A: B # x", id="colon-and-hash"),
        pytest.param("Foo", id="plain"),
        pytest.param("Nightly \U0001F680", id="non-bmp"),
        pytest.param("A\x7fB", id="delete-char"),
        pytest.param("A\x85B", id="next-line-char"),
        pytest.param("Nightly " * 20, id="long"),
    ],
)
def test_generated_trigger_list_round_trips_name(name):
    mapping = {"channels": {"#c": ["wf.yaml"]}}
    on_disk = {"wf.yaml": name}
    out = sync.generate_trigger_list(mapping, on_disk)
    assert "\n" not in out
    assert yaml.safe_load("workflows:\n" + out)["workflows"] == [name]
