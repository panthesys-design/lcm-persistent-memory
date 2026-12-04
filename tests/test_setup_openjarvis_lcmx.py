"""scripts/setup_openjarvis_lcmx.py: the OpenJarvis config edit, and one run against the real reader."""
import importlib.util
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "setup_openjarvis_lcmx.py"
READER = REPO / "adapters" / "claude-code" / "bin" / "lcmx_mcp.py"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the reader is POSIX-only")


@pytest.fixture(scope="module")
def setup():
    spec = importlib.util.spec_from_file_location("setup_openjarvis_lcmx", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENTRY = {"name": "lcm-x", "command": "/usr/bin/python3", "args": ["/opt/unit/bin/lcmx_mcp.py"]}
OTHER = {"name": "homeassistant", "url": "http://127.0.0.1:9583/x"}

EXISTING = """[engine]
default = "ollama"

[tools.mcp]   # external servers
enabled = true
servers = '[{"name": "homeassistant", "url": "http://127.0.0.1:9583/x"}]'

[agent]
default_agent = "orchestrator"
"""


def servers_of(text):
    return json.loads(tomllib.loads(text)["tools"]["mcp"]["servers"])


def test_rewrite_creates_the_table_in_an_empty_config(setup):
    parsed = tomllib.loads(setup.rewrite("", [ENTRY]))
    assert parsed == {"tools": {"mcp": {"enabled": True, "servers": json.dumps([ENTRY])}}}


def test_rewrite_keeps_other_servers_and_every_other_setting(setup):
    updated = setup.rewrite(EXISTING, [OTHER, ENTRY])
    assert servers_of(updated) == [OTHER, ENTRY]
    assert setup.without_servers(tomllib.loads(updated)) == setup.without_servers(tomllib.loads(EXISTING))
    assert "# external servers" in updated


def test_rewrite_adds_the_key_to_a_table_that_lacks_it(setup):
    updated = setup.rewrite('[tools.mcp]\nenabled = true\n\n[agent]\ndefault_agent = "simple"\n', [ENTRY])
    parsed = tomllib.loads(updated)
    assert servers_of(updated) == [ENTRY]
    assert parsed["tools"]["mcp"]["enabled"] is True and parsed["agent"] == {"default_agent": "simple"}


def test_a_path_with_an_apostrophe_still_round_trips(setup):
    entry = {**ENTRY, "args": ["/home/o'brien/unit/bin/lcmx_mcp.py"]}
    assert servers_of(setup.rewrite("", [entry])) == [entry]


def test_a_servers_value_naming_a_file_is_refused(setup):
    with pytest.raises(SystemExit, match="points at a file"):
        setup.current_servers({"tools": {"mcp": {"servers": "mcp-servers.json"}}})


def test_a_non_default_store_home_is_passed_through_env(setup, tmp_path):
    entry = setup.server_entry(READER, tmp_path)
    assert entry["command"].endswith("env") and entry["args"][0] == f"LCMX_CC_HOME={tmp_path}"
    assert entry["args"][-1] == str(READER)


def run(home, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--config", str(home / "config.toml"), *args],
                          text=True, capture_output=True, timeout=180)


def test_install_rerun_and_remove_against_the_real_reader(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(EXISTING, encoding="utf-8")
    store_home = tmp_path / "store"
    store_home.mkdir()
    install = ("--reader", str(READER), "--store-home", str(store_home))

    dry = run(tmp_path, *install, "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert config.read_text(encoding="utf-8") == EXISTING and "listed 5 tools" in dry.stdout

    first = run(tmp_path, *install)
    assert first.returncode == 0, first.stderr
    names = [server["name"] for server in servers_of(config.read_text(encoding="utf-8"))]
    assert names == ["homeassistant", "lcm-x"]
    backups = list(tmp_path.glob("config.toml.bak-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == EXISTING

    again = run(tmp_path, *install)
    assert again.returncode == 0 and "Nothing to change" in again.stdout

    removed = run(tmp_path, "--remove")
    assert removed.returncode == 0, removed.stderr
    assert servers_of(config.read_text(encoding="utf-8")) == [OTHER]
