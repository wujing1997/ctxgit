from __future__ import annotations

import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "plugins" / "codex-thread-context" / "scripts" / "ctxgit-launcher.ps1"
PACKAGE_SCRIPT = ROOT / "scripts" / "package-release.ps1"
VERSION = "0.2.0"


@unittest.skipUnless(os.name == "nt", "PowerShell bootstrap is Windows-only")
class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.plugin = self.root / "installed-plugin"
        (self.plugin / "scripts").mkdir(parents=True)
        (self.plugin / ".codex-plugin").mkdir()
        shutil.copy2(LAUNCHER, self.plugin / "scripts" / LAUNCHER.name)
        (self.plugin / ".codex-plugin" / "plugin.json").write_text(
            json.dumps({"name": "codex-thread-context", "version": VERSION}),
            encoding="utf-8",
        )
        self.runtime_home = self.root / "runtime-cache"
        self.payload = Path(os.environ["ComSpec"]).read_bytes()
        self.request_count = 0
        self.response_delay = 0.0
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
                owner.request_count += 1
                if owner.response_delay:
                    time.sleep(owner.response_delay)
                self.send_response(200)
                self.send_header("Content-Length", str(len(owner.payload)))
                self.end_headers()
                self.wfile.write(owner.payload)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.asset_url = (
            f"http://127.0.0.1:{self.server.server_port}/"
            f"ctxgit-{VERSION}-windows-x64.exe"
        )

    def tearDown(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server_thread.join(timeout=5)
        self.temp.cleanup()

    @property
    def launcher(self) -> Path:
        return self.plugin / "scripts" / LAUNCHER.name

    @property
    def cached_runtime(self) -> Path:
        return self.runtime_home / VERSION / "windows-x64" / "ctxgit.exe"

    def write_descriptor(
        self,
        *,
        version: str = VERSION,
        payload: bytes | None = None,
        sha256: str | None = None,
        size: int | None = None,
        url: str | None = None,
    ) -> None:
        content = self.payload if payload is None else payload
        descriptor = {
            "schema_version": 1,
            "plugin_version": version,
            "runtime_version": version,
            "platform": "windows",
            "architecture": "x64",
            "asset_url": url or self.asset_url,
            "asset_size": len(content) if size is None else size,
            "sha256": sha256 or hashlib.sha256(content).hexdigest(),
        }
        (self.plugin / "runtime-bootstrap.json").write_text(
            json.dumps(descriptor), encoding="utf-8"
        )

    def run_launcher(
        self,
        *arguments: str,
        environment: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            {
                "CTXGIT_RUNTIME_HOME": str(self.runtime_home),
                "CTXGIT_BOOTSTRAP_TEST": "1",
            }
        )
        if environment:
            env.update(environment)
        return subprocess.run(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.launcher),
                *arguments,
            ],
            cwd=self.plugin,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=130,
            check=False,
        )

    def status(self) -> subprocess.CompletedProcess[str]:
        return self.run_launcher("--bootstrap-status", "--json")

    def test_cold_download_cache_hit_and_argument_forwarding(self) -> None:
        self.write_descriptor()
        first = self.status()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["runtime_source"], "managed-cache")
        self.assertEqual(self.cached_runtime.read_bytes(), self.payload)
        self.assertEqual(self.request_count, 1)

        second = self.status()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.request_count, 1)

        forwarded = self.run_launcher("/d", "/c", "echo", "forwarded")
        self.assertEqual(forwarded.returncode, 0, forwarded.stderr)
        self.assertIn("forwarded", forwarded.stdout)

    def test_bad_hash_and_truncated_size_fail_closed(self) -> None:
        self.write_descriptor(sha256="0" * 64)
        bad_hash = self.status()
        self.assertEqual(bad_hash.returncode, 70)
        self.assertEqual(json.loads(bad_hash.stdout)["code"], "RUNTIME_INTEGRITY_FAILED")
        self.assertFalse(self.cached_runtime.exists())

        self.write_descriptor(size=len(self.payload) + 1)
        bad_size = self.status()
        self.assertEqual(bad_size.returncode, 70)
        self.assertEqual(json.loads(bad_size.stdout)["code"], "RUNTIME_INTEGRITY_FAILED")
        self.assertFalse(self.cached_runtime.exists())

    def test_corrupt_cache_is_quarantined_and_repaired(self) -> None:
        self.write_descriptor()
        self.cached_runtime.parent.mkdir(parents=True)
        self.cached_runtime.write_bytes(b"corrupt")
        result = self.status()
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(self.cached_runtime.read_bytes(), self.payload)
        self.assertEqual(len(list(self.cached_runtime.parent.glob("ctxgit.exe.corrupt.*"))), 1)

    def test_network_failure_does_not_create_runtime(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=5)
        self.server = None
        self.write_descriptor()
        result = self.status()
        self.assertEqual(result.returncode, 70)
        self.assertEqual(json.loads(result.stdout)["code"], "RUNTIME_DOWNLOAD_FAILED")
        self.assertFalse(self.cached_runtime.exists())

    def test_version_and_architecture_mismatch_stop_before_download(self) -> None:
        self.write_descriptor(version="0.2.1")
        mismatch = self.status()
        self.assertEqual(mismatch.returncode, 70)
        self.assertEqual(json.loads(mismatch.stdout)["code"], "RUNTIME_VERSION_MISMATCH")
        self.assertEqual(self.request_count, 0)

        self.write_descriptor()
        architecture = self.run_launcher(
            "--bootstrap-status",
            "--json",
            environment={"PROCESSOR_ARCHITEW6432": "", "PROCESSOR_ARCHITECTURE": "ARM64"},
        )
        self.assertEqual(architecture.returncode, 70)
        self.assertEqual(
            json.loads(architecture.stdout)["code"], "HOST_ARCHITECTURE_UNSUPPORTED"
        )
        self.assertEqual(self.request_count, 0)

    def test_concurrent_bootstraps_download_once(self) -> None:
        self.write_descriptor()
        self.response_delay = 0.5
        command = [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(self.launcher),
            "--bootstrap-status",
            "--json",
        ]
        env = os.environ.copy()
        env.update(
            {
                "CTXGIT_RUNTIME_HOME": str(self.runtime_home),
                "CTXGIT_BOOTSTRAP_TEST": "1",
            }
        )
        processes = [
            subprocess.Popen(
                command,
                cwd=self.plugin,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            for _ in range(2)
        ]
        results = [process.communicate(timeout=130) for process in processes]
        self.assertEqual([process.returncode for process in processes], [0, 0], results)
        self.assertEqual(self.request_count, 1)

    def test_cached_development_plugin_resolves_local_marketplace_repository(self) -> None:
        codex_home = self.root / "codex-home"
        marketplace = self.root / "marketplace"
        source_plugin = marketplace / "plugins" / "codex-thread-context"
        cached_plugin = (
            codex_home
            / "plugins"
            / "cache"
            / "personal"
            / "codex-thread-context"
            / VERSION
        )
        (source_plugin / ".codex-plugin").mkdir(parents=True)
        (cached_plugin / ".codex-plugin").mkdir(parents=True)
        (cached_plugin / "scripts").mkdir()
        manifest = json.dumps({"name": "codex-thread-context", "version": VERSION})
        (source_plugin / ".codex-plugin" / "plugin.json").write_text(
            manifest, encoding="utf-8"
        )
        (cached_plugin / ".codex-plugin" / "plugin.json").write_text(
            manifest, encoding="utf-8"
        )
        shutil.copy2(LAUNCHER, cached_plugin / "scripts" / LAUNCHER.name)
        (marketplace / "pyproject.toml").write_text(
            '[project]\nname = "ctxgit"\nversion = "0.2.0"\n', encoding="utf-8"
        )
        runtime = marketplace / ".venv" / "Scripts" / "ctxgit.exe"
        runtime.parent.mkdir(parents=True)
        shutil.copy2(Path(os.environ["ComSpec"]), runtime)
        codex_home.mkdir(exist_ok=True)
        marketplace_source = f"\\\\?\\{marketplace}"
        (codex_home / "config.toml").write_text(
            "[marketplaces.personal]\n"
            "source_type = 'local'\n"
            f"source = '{marketplace_source}'\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(cached_plugin / "scripts" / LAUNCHER.name),
                "--bootstrap-status",
                "--json",
            ],
            env={**os.environ, "CODEX_HOME": str(codex_home)},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        status = json.loads(result.stdout)
        self.assertEqual(status["runtime_source"], "marketplace-repo-venv-exe")
        self.assertTrue(Path(status["runtime_path"]).samefile(runtime))


@unittest.skipUnless(os.name == "nt", "Release packaging is Windows-only")
class ReleasePackagingTests(unittest.TestCase):
    def test_release_zip_contains_pinned_runtime_descriptor_without_exe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            runtime = output / f"ctxgit-{VERSION}-windows-x64.exe"
            runtime.write_bytes(b"test-runtime")
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(PACKAGE_SCRIPT),
                    "-Version",
                    VERSION,
                    "-OutputDirectory",
                    str(output),
                    "-SkipBuild",
                ],
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            summary = json.loads(result.stdout)
            archive = Path(summary["plugin_zip"])
            with zipfile.ZipFile(archive) as bundle:
                names = set(bundle.namelist())
                self.assertIn(".agents/plugins/marketplace.json", names)
                self.assertIn(
                    "plugins/codex-thread-context/runtime-bootstrap.json", names
                )
                self.assertIn(
                    "plugins/codex-thread-context/skills/merge-current-fork/SKILL.md",
                    names,
                )
                self.assertNotIn(
                    "plugins/codex-thread-context/.mcp.json",
                    names,
                )
                self.assertFalse(
                    any("old-project-context" in name for name in names),
                    names,
                )
                self.assertNotIn(
                    f"plugins/codex-thread-context/{runtime.name}", names
                )
                descriptor = json.loads(
                    bundle.read(
                        "plugins/codex-thread-context/runtime-bootstrap.json"
                    ).decode("utf-8-sig")
                )
                plugin = json.loads(
                    bundle.read(
                        "plugins/codex-thread-context/.codex-plugin/plugin.json"
                    ).decode("utf-8-sig")
                )
            self.assertEqual(plugin["version"], VERSION)
            self.assertEqual(descriptor["runtime_version"], VERSION)
            self.assertEqual(descriptor["asset_size"], len(b"test-runtime"))
            self.assertEqual(
                descriptor["sha256"], hashlib.sha256(b"test-runtime").hexdigest()
            )
            self.assertTrue((output / "SHA256SUMS.txt").exists())
