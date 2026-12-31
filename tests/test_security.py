"""導入後の検査を模擬スキャナーで実行する。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestSecurity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(
            ["sh", ROOT / "install.sh"],
            cwd=self.project,
            capture_output=True,
            check=True,
        )
        self.script = self.project / ".harness/scripts/security"
        self.tool = self.root / "trivy"
        self.tool.write_text(
            f"#!{sys.executable} -B\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "files = [str(p) for p in Path('.').rglob('*') if p.is_file()]\n"
            "Path(os.environ['LOG']).write_text(json.dumps([sys.argv[1:], files]))\n"
            "print('RAW_SECRET', file=sys.stderr)\n"
            "print(os.environ['RESULT'])\n"
            "sys.exit(int(os.environ['FAIL']))\n"
        )
        self.tool.chmod(0o755)
        self.log = self.root / "log"

    def scan(self, *args, results=None, fail=0, code=0):
        env = dict(
            os.environ,
            PATH=str(self.root) + os.pathsep + os.environ["PATH"],
            LOG=str(self.log),
            FAIL=str(fail),
            RESULT=json.dumps(
                {
                    "SchemaVersion": 2,
                    "ArtifactType": "container_image"
                    if "image" in args
                    else "filesystem",
                    "Results": results,
                }
            ),
        )
        proc = subprocess.run(
            [self.script, *args],
            check=False,
            env=env,
            cwd=self.project,
            capture_output=True,
            text=True,
        )
        self.assertNotIn("RAW_SECRET", proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, code, proc.stderr + proc.stdout)
        return json.loads(proc.stdout)

    def test_scans_only_requested_lock_and_includes_dev(self):
        (self.project / "backend").mkdir()
        (self.project / "backend/uv.lock").write_text("fixture")
        (self.project / "private.txt").write_text("unrelated")
        result = {"Target": "uv.lock", "Type": "uv", "Packages": [{"Name": "demo"}]}
        report = self.scan("lock", "backend/uv.lock", results=[result])
        self.assertEqual(report["status"], "passed")
        argv, files = json.loads(self.log.read_text())
        self.assertIn("--include-dev-deps", argv)
        self.assertIn("--offline-scan", argv)
        self.assertEqual(files, ["uv.lock"])

    def test_vulnerabilities_and_incomplete_results(self):
        (self.project / "pnpm-lock.yaml").write_text("fixture")
        result = {
            "Target": "pnpm-lock.yaml",
            "Type": "pnpm",
            "Packages": [{"Name": "demo"}],
            "Vulnerabilities": [
                {
                    "Severity": "HIGH",
                    "VulnerabilityID": "CVE-2025-12345",
                    "Title": "RAW_SECRET",
                }
            ],
        }
        args = ("lock", "pnpm-lock.yaml")
        report = self.scan(*args, results=[result], code=1)
        self.assertEqual(report["status"], "findings")
        self.assertIn("CVE-2025-12345", str(report))
        results: object
        for results in (None, [], [{}], [dict(result, Type="uv")]):
            self.assertEqual(
                self.scan(*args, results=results, code=2)["status"], "unknown"
            )
        self.scan(*args, results=[result], fail=1, code=2)

    def test_unsafe_or_missing_targets_do_not_start_scanner(self):
        (self.root / "uv.lock").write_text("fixture")
        (self.project / "outside").symlink_to(self.root)
        for arg in ("outside/uv.lock", "../uv.lock", "missing/uv.lock", "other.txt"):
            self.scan("lock", arg, code=2)
        self.assertFalse(self.log.exists())

    def test_image_only_uses_local_engine(self):
        self.scan("image", "app:test", results=[{"Type": "debian", "Packages": [{}]}])
        args, _ = json.loads(self.log.read_text())
        self.assertEqual(args[args.index("--image-src") + 1], "docker")
        self.assertEqual(args[-1], "app:test")

    def test_short_summary_prioritizes_critical_without_hiding_count(self):
        results = [
            {
                "Type": "debian",
                "Packages": [{"Name": "test"}],
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": str(i),
                        "Severity": "LOW" if i < 12 else "CRITICAL",
                    }
                    for i in range(13)
                ],
            }
        ]
        summary = self.scan("image", "app:test", results=results, code=1)
        self.assertEqual(summary["count"], 13)
        self.assertEqual(len(summary["findings"]), 10)
        self.assertEqual(summary["findings"][0]["severity"], "CRITICAL")
        full = self.scan("--all", "image", "app:test", results=results, code=1)
        self.assertEqual(len(full["findings"]), 13)

    def test_scanner_execution_error_does_not_pass(self):
        (self.project / "uv.lock").write_text("test")
        self.tool.write_text("#!/bin/sh\nexit 127\n")
        self.scan("lock", "uv.lock", code=2)

    def test_secrets_suppress_matched_text_and_exclude_local_files(self):
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        (self.project / "src.py").write_text("sample")
        (self.project / "scratch").symlink_to(self.root)
        (self.project / ".gitignore").write_text("ignored\n")
        (self.project / "ignored").write_text("local")
        result = {
            "Target": "src.py",
            "Secrets": [{"RuleID": "sample", "StartLine": 4, "Match": "RAW_SECRET"}],
        }
        self.scan("secrets", results=[result], code=1)
        args, files = json.loads(self.log.read_text())
        self.assertIn("secret", args)
        self.assertIn("files/src.py", files)
        self.assertNotIn("files/ignored", files)
        self.assertFalse(any(name.startswith("files/scratch") for name in files))
