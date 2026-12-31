"""初期設定の検査を、一時的な Git リポジトリで確認する。"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = ".agents/skills/kickoff/scripts/check-docs.sh"
DOCUMENTS = (
    "docs/PRODUCT.md",
    "docs/SECURITY.md",
    "docs/ARCHITECTURE.md",
    "REVIEW.md",
)


class InstalledProject(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "project A"
        self.project.mkdir()
        # 個人の Git 設定（除外設定や署名）の影響を受けないようにする。
        self.env = {
            **os.environ,
            "HOME": temp.name,
            "XDG_CONFIG_HOME": temp.name,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.invalid")
        self.run_command("sh", ROOT / "install.sh")
        for name in DOCUMENTS:
            (self.project / name).write_text("# 題名\n\n決めた内容\n")
        for name in ("docs/DESIGN.md", "docs/OPERATIONS.md"):
            (self.project / name).unlink()

    def run_command(self, *command, check=True):
        return subprocess.run(
            command,
            cwd=self.project,
            env=self.env,
            text=True,
            capture_output=True,
            check=check,
            timeout=15,
        )

    def git(self, *args):
        return self.run_command("git", *args).stdout

    def commit(self, *paths):
        self.git("add", "--", *paths)
        self.git("commit", "-q", "-m", "test")

    def check(self, *args, problem=None):
        result = self.run_command("sh", CHECK, *args, check=False)
        if problem:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(problem, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)


class TestSetup(InstalledProject):
    def test_committed_setup_works_in_a_new_worktree(self):
        self.check()
        self.commit(".")
        self.check("HEAD")
        worktree = self.project.with_name("worktree")
        self.git("worktree", "add", "-q", str(worktree))
        self.project = worktree
        self.check()

    def test_documents_alone_are_not_a_complete_setup(self):
        self.commit("docs", "REVIEW.md")
        self.check()
        self.check("HEAD", problem=".harness/manifest.json")

    def test_each_missing_part_is_reported(self):
        self.commit(".")
        for name, text in [
            (".harness/agents/worker.md", None),
            (".agents/skills/build/SKILL.md", None),
            (".agents/skills/verify/SKILL.md", None),
            (".codex/agents/worker.toml", None),
            (".claude/skills/build", None),
            (".harness/VERSION", "9.9.9\n"),
            ("AGENTS.md", "共通部分を追記する前の内容\n"),
        ]:
            with self.subTest(name=name):
                path = self.project / name
                path.unlink()
                if text:
                    path.write_text(text)
                self.check(problem=name)
                self.check("HEAD")
                self.commit(name)
                self.check("HEAD", problem=name)
                self.git("reset", "-q", "--hard", "HEAD~1")

    def test_links_and_permissions_are_checked(self):
        self.commit(".")
        link = self.project / ".claude/skills/build"
        link.unlink()
        link.symlink_to("../../.agents/skills/unknown")
        script = self.project / ".harness/scripts/next"
        script.chmod(0o644)
        custom = self.project / ".claude/skills/removed"
        custom.symlink_to("../../.agents/skills/removed")
        self.commit(".")
        for args in ((), ("HEAD",)):
            for problem in (
                ".claude/skills/build",
                ".claude/skills/removed",
                ".harness/scripts/next",
            ):
                self.check(*args, problem=problem)

    def test_new_skill_requires_its_link(self):
        skill = self.project / ".agents/skills/add-api/SKILL.md"
        skill.parent.mkdir()
        skill.write_text("手順")
        self.commit(".")
        self.check("HEAD", problem=".claude/skills/add-api")
        self.run_command(".harness/scripts/sync-skills")
        self.commit(".")
        self.check("HEAD")

    def test_ignored_files_are_found_before_committing(self):
        with (self.project / ".gitignore").open("a") as file:
            file.write(".codex/\n")
        self.check(problem=".codex/agents/worker.toml")

    def test_missing_harness_and_unknown_reference(self):
        self.commit(".")
        self.check("unknown", problem="unknown")
        shutil.rmtree(self.project / ".harness")
        self.check(problem=".harness")

    def test_comments_are_not_document_content(self):
        path = self.project / DOCUMENTS[0]
        for text, valid in [
            ("# 題名\n<!-- 説明 -->\n", False),
            ("# 題名\n<!--\n説明\n\n続き\n-->\n", False),
            ("# 題名\n<!-- a --> <!-- b\nc -->  \n", False),
            ("# 題名\n<!-- a --> 本文\n", True),
            ("# 題名\n<!--\n説明\n--> 本文\n", True),
            ("# 題名\n本文 <!-- a -->\n", True),
            ("# 題名\n本文\n<!--\n【未記入】\n-->\n", False),
        ]:
            with self.subTest(text=text):
                path.write_text(text)
                self.check(problem=None if valid else DOCUMENTS[0])


if __name__ == "__main__":
    unittest.main()
