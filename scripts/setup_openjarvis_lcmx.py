#!/usr/bin/env python3
"""Register LCM-X's read-only MCP reader with OpenJarvis.

It adds one entry named "lcm-x" to `[tools.mcp] servers` in OpenJarvis's config.toml, so
tool-using agents get lcm_recall, lcm_grep, lcm_expand, lcm_load_session and lcm_describe
over one LCM-X store. The reader opens the store read-only.

    python3 setup_openjarvis_lcmx.py --reader /abs/path/to/bin/lcmx_mcp.py
    python3 setup_openjarvis_lcmx.py --reader ... --dry-run     # show the change, write nothing
    python3 setup_openjarvis_lcmx.py --remove                    # take the entry out again

Needs Python 3.11+ on macOS, Linux or WSL2 (the reader does not run on native Windows).
Standard library only. config.toml is backed up before any write and restored if the
result does not parse back to exactly the intended change.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("This script needs Python 3.11 or newer.")
if os.name == "nt":
    sys.exit("The LCM-X reader does not run on native Windows; run this inside WSL2.")

import tomllib

NAME = "lcm-x"
TOOLS = ["lcm_recall", "lcm_grep", "lcm_expand", "lcm_load_session", "lcm_describe"]
DEFAULT_STORE_HOME = Path.home() / ".lcm-x" / "claude-code"


def config_path() -> Path:
    """OpenJarvis's own order: $OPENJARVIS_CONFIG, $OPENJARVIS_HOME, $XDG_DATA_HOME, ~/.openjarvis."""
    if os.environ.get("OPENJARVIS_CONFIG"):
        return Path(os.environ["OPENJARVIS_CONFIG"]).expanduser().resolve()
    if os.environ.get("OPENJARVIS_HOME"):
        root = Path(os.environ["OPENJARVIS_HOME"]).expanduser()
    elif os.environ.get("XDG_DATA_HOME"):
        root = Path(os.environ["XDG_DATA_HOME"]).expanduser() / "openjarvis"
    else:
        root = Path.home() / ".openjarvis"
    return (root / "config.toml").resolve()


def server_entry(reader: Path, store_home: Path | None) -> dict:
    """OpenJarvis passes no env to a stdio server, so a non-default store home goes through env(1)."""
    python = shutil.which("python3") or sys.executable
    if store_home is None:
        return {"name": NAME, "command": python, "args": [str(reader)]}
    env = shutil.which("env") or "/usr/bin/env"
    return {"name": NAME, "command": env, "args": [f"LCMX_CC_HOME={store_home}", python, str(reader)]}


def smoke(entry: dict) -> list[str]:
    """Start the server as OpenJarvis will and return the tool names it lists."""
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "openjarvis-setup", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    done = subprocess.run([entry["command"], *entry["args"]], text=True, capture_output=True, timeout=120,
                          input="".join(json.dumps(r) + "\n" for r in requests))
    for line in done.stdout.splitlines():
        try:
            reply = json.loads(line)
        except ValueError:
            continue
        if reply.get("id") == 2 and "result" in reply:
            return [tool["name"] for tool in reply["result"].get("tools", [])]
    raise SystemExit("The reader did not answer tools/list. Its stderr:\n" + (done.stderr.strip() or "(empty)"))


def current_servers(parsed: dict) -> tuple[list[dict], str]:
    raw = parsed.get("tools", {}).get("mcp", {}).get("servers", "")
    if raw in ("", None):
        return [], ""
    if not isinstance(raw, str):
        raise SystemExit("[tools.mcp] servers is not a string; edit config.toml by hand (entry printed above).")
    try:
        value = json.loads(raw)
    except ValueError:
        raise SystemExit(f"[tools.mcp] servers points at a file ({raw!r}); add the entry printed above to "
                         "that JSON file by hand.") from None
    value = [value] if isinstance(value, dict) else value
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise SystemExit("[tools.mcp] servers is not a JSON list of objects; edit config.toml by hand.")
    return value, raw


def toml_string(text: str) -> str:
    return f"'{text}'" if "'" not in text and "\n" not in text else json.dumps(text)


def rewrite(text: str, servers: list[dict]) -> str:
    """Set the servers line inside [tools.mcp], adding the table when the file has none."""
    line = f"servers = {toml_string(json.dumps(servers))}"
    lines = text.splitlines()
    header = next((i for i, row in enumerate(lines) if re.fullmatch(r"\s*\[\s*tools\s*\.\s*mcp\s*\]\s*(#.*)?", row)), None)
    if header is None:
        block = ["[tools.mcp]", "enabled = true", line]
        return "\n".join(lines + ([""] if lines and lines[-1].strip() else []) + block) + "\n"
    end = next((i for i in range(header + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
    for i in range(header + 1, end):
        if re.match(r"\s*servers\s*=", lines[i]):
            lines[i] = line
            break
    else:
        lines.insert(header + 1, line)
    return "\n".join(lines) + "\n"


def without_servers(parsed: dict) -> dict:
    copy = json.loads(json.dumps(parsed, default=str))
    copy.get("tools", {}).get("mcp", {}).pop("servers", None)
    if copy.get("tools", {}).get("mcp") in ({}, {"enabled": True}):
        copy["tools"].pop("mcp")
    if copy.get("tools") == {}:
        copy.pop("tools")
    return copy


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--reader", type=Path, help="absolute path to the unit's bin/lcmx_mcp.py")
    parser.add_argument("--store-home", type=Path,
                        help=f"LCM-X store home to read (default: {DEFAULT_STORE_HOME})")
    parser.add_argument("--config", type=Path, help="OpenJarvis config.toml (default: OpenJarvis's own)")
    parser.add_argument("--dry-run", action="store_true", help="print the change and write nothing")
    parser.add_argument("--remove", action="store_true", help="remove the lcm-x entry")
    args = parser.parse_args()

    target = (args.config.expanduser().resolve() if args.config else config_path())
    text = target.read_text(encoding="utf-8") if target.exists() else ""
    parsed = tomllib.loads(text)

    if args.remove:
        entry = None
    else:
        if not args.reader:
            parser.error("--reader is required unless --remove is given")
        reader = args.reader.expanduser()
        if not reader.is_absolute() or not reader.is_file():
            parser.error(f"--reader must be an absolute path to an existing file: {reader}")
        store_home = args.store_home.expanduser().resolve() if args.store_home else None
        entry = server_entry(reader.resolve(), store_home)
        print("Server entry:\n  " + json.dumps(entry))
        found = smoke(entry)
        missing = [name for name in TOOLS if name not in found]
        if missing:
            raise SystemExit(f"The reader started but did not list: {', '.join(missing)}")
        print(f"Reader check: started and listed {len(found)} tools ({', '.join(found)}).")
        database = (store_home or DEFAULT_STORE_HOME) / "lcm.db"
        if not database.exists():
            print(f"Note: {database} does not exist yet. The tools will load but return nothing until "
                  "LCM-X for Claude Code has captured a session into that store home.")

    existing, _ = current_servers(parsed)
    servers = [item for item in existing if item.get("name") != NAME] + ([entry] if entry else [])
    if servers == existing:
        print(f"Nothing to change in {target}.")
        return 0
    if parsed.get("tools", {}).get("mcp", {}).get("enabled") is False:
        print("Warning: [tools.mcp] enabled = false in this config; OpenJarvis will not load any MCP "
              "server until you set it to true. This script leaves that setting alone.")

    updated = rewrite(text, servers)
    reparsed = tomllib.loads(updated)
    if current_servers(reparsed)[0] != servers or without_servers(reparsed) != without_servers(parsed):
        raise SystemExit("Could not make this change safely by editing the text; nothing was written. "
                         "Add the entry printed above to [tools.mcp] servers by hand.")

    if args.dry_run:
        print(f"Dry run. {target} would become:\n\n{updated}")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if target.exists():
        backup = target.with_name(f"{target.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(target, backup)
    target.write_text(updated, encoding="utf-8")
    try:
        ok = current_servers(tomllib.loads(target.read_text(encoding="utf-8")))[0] == servers
    except (tomllib.TOMLDecodeError, SystemExit):
        ok = False
    if not ok:
        if backup:
            shutil.copy2(backup, target)
        else:
            target.unlink()
        raise SystemExit("The written file did not read back correctly; the original was restored.")
    print(f"Wrote {target}" + (f" (backup: {backup})" if backup else "") + ".")
    if entry:
        print("Restart any running OpenJarvis server (jarvis restart), then try:\n"
              '  jarvis ask --agent orchestrator "Use lcm_grep to search my history for <a word you know is there>"')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
