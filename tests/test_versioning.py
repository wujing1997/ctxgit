from __future__ import annotations

import json
from pathlib import Path
import tomllib
import unittest

import ctxgit


ROOT = Path(__file__).resolve().parents[1]


class VersioningTests(unittest.TestCase):
    def test_python_package_plugin_and_launcher_are_in_sync(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        plugin = json.loads(
            (
                ROOT
                / "plugins"
                / "codex-thread-context"
                / ".codex-plugin"
                / "plugin.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(project["project"]["version"], ctxgit.__version__)
        self.assertEqual(plugin["version"].split("+", 1)[0], ctxgit.__version__)
        self.assertNotIn("mcpServers", plugin)
        self.assertFalse(
            (ROOT / "plugins" / "codex-thread-context" / ".mcp.json").exists()
        )
        self.assertFalse(
            (ROOT / "plugins" / "codex-thread-context" / "runtime-bootstrap.json").exists(),
            "the source plugin must stay in development mode",
        )
