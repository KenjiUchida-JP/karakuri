"""PR レポートの保存先と更新を一時リポジトリで確認する。"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "core/scripts/report"


class TestReport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.main = Path(temp.name).resolve() / "main project"
        self.worker = Path(temp.name) / "worker"
        self.page = self.main / ".reports/pr-42/index.html"
        self.main.mkdir()
        self.git("init", "-q", "-b", "main")
        shutil.copy(ROOT / "templates/.gitignore", self.main)
        self.git("worktree", "add", "-q", "--orphan", "-b", "issue-7", self.worker)

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.main, capture_output=True, check=True
        ).stdout

    def report(self, *args, pr="42", success=True):
        result = subprocess.run(
            [
                REPORT,
                f"https://github.com/example/project/pull/{pr}",
                "--head",
                "a" * 40,
                "--title",
                "変更 <script>alert(1)</script>",
                "--change",
                "表示 & 操作",
                "--tests",
                "9 件合格",
                "--unchecked",
                "実サービス",
                *args,
            ],
            cwd=self.worker,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        if not success:
            self.assertEqual(result.stdout, "")
        return result.stdout.strip()

    def test_ignored_even_before_generation(self):
        self.git("check-ignore", "-q", "--", ".reports/pr-42/index.html")
        self.git("check-ignore", "-q", "--", ".reports/pr-42/demo.webm")

    def test_refuses_to_write_without_ignore_rule(self):
        (self.main / ".gitignore").write_text("!/.reports/\n!/.reports/**\n")
        self.report(success=False)
        self.assertFalse(self.page.exists())

    def test_comparison_images(self):
        before = self.worker / "before.png"
        after = self.worker / "after.png"
        before.write_bytes(b"before")
        after.write_bytes(b"after")
        self.report("--media", before, "--media", after)
        html = self.page.read_text()
        self.assertEqual(html.count("data:image/png;base64,"), 2)
        self.assertLess(html.index("変更前"), html.index("変更後"))

    def test_worker_writes_only_main_and_replaces_its_pr(self):
        video = self.worker.parent / "demo.webm"
        video.write_bytes(b"sample")
        self.assertEqual(self.report("--media", video), str(self.page))
        self.assertFalse((self.worker / ".reports").exists())
        html = self.page.read_text()
        self.assertIn("data:video/webm;base64,c2FtcGxl", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("表示 &amp; 操作", html)
        self.assertIn("9 件合格", html)
        self.assertIn("実サービス", html)
        self.assertIn("a" * 40, html)
        self.assertIn("https://github.com/example/project/pull/42", html)
        self.report(pr="43")
        self.assertEqual(self.page.read_text(), html)
        self.report("--media", "missing.webm", success=False)
        self.assertEqual(self.page.read_text(), html)
        self.report()
        self.git("worktree", "remove", self.worker)
        self.assertNotIn("<video", self.page.read_text())
        self.assertNotIn(b".reports", self.git("status", "--porcelain"))

    def test_rejects_unsafe_destination_and_invalid_input(self):
        self.report(pr="../bad", success=False)
        self.report("--change", "2", "--change", "3", "--change", "4", success=False)
        self.assertFalse(self.page.exists())
        (self.main / ".reports").symlink_to(self.worker, target_is_directory=True)
        self.report(success=False)
        self.assertFalse((self.worker / "pr-42").exists())
