- New: `scripts/setup_openjarvis_lcmx.py` registers the read-only MCP reader with OpenJarvis by adding one `lcm-x`
  entry to `[tools.mcp] servers` in its `config.toml`. It checks that the reader starts, keeps other servers and
  settings, backs the file up first, and supports `--dry-run` and `--remove`. macOS, Linux and WSL2 only.
