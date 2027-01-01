"""担当の作業ツリーを Issue 番号の名前で用意する処理を、一時リポジトリで検証する。"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "core/scripts/worktree"


class TestWorktree(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.origin, self.project = root / "origin", root / "test project"
        self.git("init", "-q", "-b", "develop", self.origin, cwd=root)
        self.commit(self.origin, "first")
        self.git("clone", "-q", self.origin, self.project, cwd=root)
        settings = self.project / ".claude/settings.json"
        settings.parent.mkdir()
        settings.write_bytes((ROOT / "templates/.claude/settings.json").read_bytes())
        self.trees = self.project / ".claude/worktrees"
        self.bin = root / "bin"
        self.bin.mkdir()
        self.tool("gh", 'echo \'{"defaultBranchRef":{"name":"develop"}}\'')
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "CLAUDE_CODE_SESSION_ID": "mine",
        }

    def tool(self, name, script):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o700)

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=cwd or self.project,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, folder, text):
        (folder / "a.txt").write_text(text)
        self.git("add", "a.txt", cwd=folder)
        self.git("commit", "-q", "-m", text, cwd=folder)

    def reserve(self, number):
        return subprocess.run(
            [SCRIPT, str(number)],
            cwd=self.project,
            env=self.env,
            check=False,
            capture_output=True,
            text=True,
        )

    def hook(self, name="agent-abc", cwd=None, session="mine"):
        return subprocess.run(
            [SCRIPT, "--hook"],
            cwd=self.project,
            env=self.env,
            input=json.dumps(
                {
                    "name": name,
                    "cwd": str(cwd or self.project),
                    "session_id": session,
                }
            ),
            check=False,
            capture_output=True,
            text=True,
        )

    def created(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return Path(result.stdout.splitlines()[-1])

    def branch(self, folder):
        return self.git("branch", "--show-current", cwd=folder)

    def test_reserved_issue_names_folder_and_branch(self):
        # 手元の develop が遅れていても、最新の開発先から始める。
        self.commit(self.origin, "second")
        self.assertEqual(self.reserve(42).returncode, 0)
        path = self.created(self.hook())
        self.assertEqual(path, self.trees / "issue-42")
        self.assertEqual(self.branch(path), "issue-42")
        self.assertEqual((path / "a.txt").read_text(), "second")
        # 予約は 1 回だけ使う。
        other = self.created(self.hook())
        self.assertEqual(other, self.trees / "agent-abc")
        self.assertEqual(self.branch(other), "worktree-agent-abc")

    def test_existing_work_is_continued(self):
        old = self.trees / "agent-old"
        self.git("worktree", "add", "-q", "-b", "issue-42", old)
        (old / "draft").write_text("未コミット")
        self.reserve(42)
        self.assertEqual(self.created(self.hook()), old)
        self.assertEqual((old / "draft").read_text(), "未コミット")

        self.git("branch", "issue-43")
        self.reserve(43)
        self.assertEqual(self.branch(self.created(self.hook())), "issue-43")

        self.git("switch", "-q", "-c", "issue-44", cwd=self.origin)
        self.commit(self.origin, "pushed")
        self.git("fetch", "-q")
        self.reserve(44)
        path = self.created(self.hook(cwd=old))
        self.assertEqual(path, self.trees / "issue-44")
        self.assertEqual((path / "a.txt").read_text(), "pushed")

    def test_work_starts_from_default_branch_on_github(self):
        # 既定を変えても、手元の origin/HEAD は clone 時のままになる。
        self.git("branch", "main", cwd=self.origin)
        self.git("fetch", "-q")
        self.git("remote", "set-head", "origin", "main")
        self.commit(self.origin, "second")
        self.commit(self.project, "ユーザーの作業中")
        self.reserve(42)
        path = self.created(self.hook())
        self.assertEqual((path / "a.txt").read_text(), "second")
        self.git("remote", "set-head", "origin", "--delete")
        self.reserve(43)
        path = self.created(self.hook())
        self.assertEqual((path / "a.txt").read_text(), "second")

    def test_unknown_default_branch_stops_before_start(self):
        self.tool("gh", "echo 'HTTP 401' >&2; exit 1")
        result = self.reserve(42)
        self.assertEqual(result.returncode, 1)
        self.assertIn("GitHub の操作に失敗しました", result.stderr)
        self.assertEqual(self.created(self.hook()), self.trees / "agent-abc")

    def test_main_tree_is_not_given_to_worker(self):
        self.git("switch", "-q", "-c", "issue-42")
        self.reserve(42)
        result = self.hook()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("メインの作業ツリー", result.stderr)

    def test_other_session_does_not_take_reservation(self):
        self.reserve(42)
        other = self.created(self.hook(session="other"))
        self.assertEqual(other, self.trees / "agent-abc")
        self.assertEqual(self.created(self.hook()), self.trees / "issue-42")

    def test_git_without_nul_output(self):
        real = shutil.which("git")
        self.tool(
            "git",
            'case " $* " in *" worktree list "*" -z "*) exit 129;; esac\n'
            f'exec "{real}" "$@"',
        )
        self.reserve(42)
        path = self.created(self.hook())
        self.assertEqual(path, self.trees / "issue-42")
        self.reserve(42)
        self.assertEqual(self.created(self.hook()), path)

    def test_deleted_folder_is_recreated(self):
        self.reserve(42)
        path = self.created(self.hook())
        self.commit(path, "committed")
        shutil.rmtree(path)
        self.reserve(42)
        self.assertEqual(self.created(self.hook()), path)
        self.assertEqual((path / "a.txt").read_text(), "committed")

    def test_named_session_does_not_take_reservation(self):
        self.reserve(42)
        path = self.created(self.hook("my-work"))
        self.assertEqual(path, self.trees / "my-work")
        self.git("switch", "-q", "-c", "feat/x", cwd=path)
        self.assertEqual(self.created(self.hook("my-work")), path)
        nested = self.created(self.hook("feature/foo"))
        self.assertEqual(nested, self.trees / "feature+foo")
        self.assertEqual(self.created(self.hook()), self.trees / "issue-42")

    def test_second_reservation_waits_for_first_start(self):
        self.assertEqual(self.reserve(42).returncode, 0)
        self.assertEqual(self.reserve(42).returncode, 0)
        refused = self.reserve(43)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("#42", refused.stderr)
        # 起動に失敗して残った予約は、次の起動を妨げない。
        (record,) = Path(self.project, ".git").glob("harness-worktree")
        os.utime(record, (0, 0))
        self.assertEqual(self.reserve(43).returncode, 0)
        self.assertEqual(self.created(self.hook()), self.trees / "issue-43")
        # 古い予約を、関係のない担当に使わない。
        self.reserve(44)
        os.utime(record, (0, 0))
        self.assertEqual(self.created(self.hook()), self.trees / "agent-abc")

    def test_missing_hook_setting_is_reported(self):
        for content in (None, "{}", "壊れた設定"):
            with self.subTest(content=content):
                settings = self.project / ".claude/settings.json"
                settings.unlink(missing_ok=True)
                if content:
                    settings.write_text(content)
                result = self.reserve(42)
                self.assertEqual(result.returncode, 1)
                self.assertIn("WorktreeCreate", result.stderr)
                self.assertEqual(
                    self.created(self.hook()).name.partition("-")[0], "agent"
                )

    def test_failure_returns_no_path(self):
        (self.trees / "issue-42").mkdir(parents=True)
        (self.trees / "issue-42/mine").touch()
        self.reserve(42)
        for result in (
            self.hook(),
            self.hook("../outside"),
            self.hook("a//b"),
            self.hook(""),
        ):
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr)
        self.assertTrue((self.trees / "issue-42/mine").exists())
        self.assertEqual(self.reserve("x").returncode, 2)
