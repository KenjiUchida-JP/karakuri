"""ダッシュボードを一時リポジトリと模擬セッションで検証する。"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parents[1] / "core/scripts/dashboard"


class TestDashboard(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "test project"
        self.project.mkdir()
        cli = self.root / "claude"
        cli.write_text(
            '#!/bin/sh\nset -eu\n[ "$1 $2 $3" = "agents --json --cwd" ]\n'
            '[ "$4" = "$PWD" ]\ncat ../sessions\n'
        )
        cli.chmod(0o700)

    def dashboard(self, rows):
        (self.root / "sessions").write_text(json.dumps(rows))
        return subprocess.run(
            [DASHBOARD],
            check=False,
            cwd=self.project,
            env={
                **os.environ,
                "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
            },
            capture_output=True,
            text=True,
            timeout=15,
        )

    def init(self, branch):
        subprocess.run(
            ["git", "init", "-q", "-b", branch], cwd=self.project, check=True
        )

    def test_session_and_worktree_are_independent(self):
        self.init("issue-42")
        (self.project / "PRIVATE").touch()
        result = self.dashboard(
            [
                {
                    "kind": "interactive",
                    "pid": 123,
                    "status": "idle",
                    "name": "PRIVATE",
                },
                {
                    "kind": "background",
                    "id": "abc",
                    "state": "blocked",
                    "waitingFor": "permission prompt",
                },
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PID 123  待機中", result.stdout)
        self.assertIn("abc  要対応（許可）", result.stdout)
        self.assertIn("#42  初回コミット前  変更 1 件", result.stdout)
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        self.assertEqual(self.dashboard([]).stdout.count("該当なし"), 1)

    def test_empty_and_unavailable_are_distinct(self):
        self.init("main")
        empty = self.dashboard([])
        self.assertEqual(empty.returncode, 0)
        self.assertEqual(empty.stdout.count("該当なし"), 2)
        failed = self.dashboard({"error": "PRIVATE"})
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("取得失敗", failed.stdout)
        self.assertEqual(failed.stdout.count("該当なし"), 1)
        self.assertNotIn("PRIVATE", failed.stdout + failed.stderr)
