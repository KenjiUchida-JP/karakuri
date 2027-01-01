"""ダッシュボードを一時リポジトリと模擬セッションで検証する。"""

import json
import os
import pty
import signal
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parents[1] / "core/scripts/dashboard"
SESSION = "11111111-2222-3333-4444-555555555555"
LIVE = {"kind": "interactive", "pid": 123, "status": "busy", "sessionId": SESSION}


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

        self.logs = self.root / "config/projects/any-name"
        self.env = {
            **os.environ,
            "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
            "CLAUDE_CONFIG_DIR": str(self.root / "config"),
        }

    def dashboard(self, rows, *options):
        (self.root / "sessions").write_text(json.dumps(rows))
        return subprocess.run(
            [DASHBOARD, *options],
            check=False,
            cwd=self.project,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def use(self, tool, seconds, branch="issue-42", **data):
        """指定した秒数だけ前にツールを使った記録を返す。"""
        if tool == "Bash":
            data.setdefault("command", "PRIVATE")
        moment = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        return {
            "type": "assistant",
            "timestamp": moment.isoformat(timespec="milliseconds").replace(
                "+00:00", "Z"
            ),
            "gitBranch": branch,
            "cwd": str(self.project),
            "message": {
                "content": [
                    {"type": "text", "text": "PRIVATE"},
                    {"type": "tool_use", "name": tool, "input": data},
                ]
            },
        }

    def log(self, *records, agent="worker", session=SESSION):
        path = self.logs / session / "subagents" / f"agent-{agent}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(
                (r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n"
                for r in records
            )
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

    def test_recent_operations_are_shown_without_contents(self):
        self.init("issue-42")
        inside = str(self.project / "src/chart.ts")
        self.log(
            self.use("Read", 90, file_path="/elsewhere/PRIVATE/note.md"),
            self.use("Edit", 60, file_path=inside, new_string="PRIVATE"),
            self.use("Bash", 30, command="PRIVATE", description="テストを\x1b[31m実行"),
            "書きかけの行 PRIVATE",
        )
        self.log(self.use("Bash", 40, command="PRIVATE"), agent="reviewer")
        self.log(self.use("Edit", 5, branch="develop", description="対象外"), agent="x")
        result = self.dashboard([LIVE])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"変更 0 件  最後の動き 3\d秒前")
        shown = [line.split()[1:] for line in result.stdout.splitlines()[-3:]]
        self.assertEqual(
            shown,
            [["Bash", "テストを", "[31m実行"], ["Bash"], ["Edit", "src/chart.ts"]],
        )
        self.assertNotIn("\x1b", result.stdout)
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)

        self.log(self.use("Read", 1, file_path="/elsewhere/PRIVATE/note.md"))
        result = self.dashboard([LIVE])
        self.assertIn("Read    note.md\n", result.stdout)
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)

    def test_descriptions_of_other_tools_are_hidden(self):
        self.init("issue-42")
        self.log(
            self.use("mcp__tracker__create", 3, description="PRIVATE"),
            self.use("TaskCreate", 2, description="PRIVATE"),
            self.use("Agent", 1, description="独立レビュー", prompt="PRIVATE"),
        )
        output = self.dashboard([LIVE]).stdout
        self.assertIn("Agent   独立レビュー\n", output)
        self.assertIn("mcp__tracker__create\n", output)
        self.assertNotIn("PRIVATE", output)

    def test_command_name_is_shown_without_arguments(self):
        self.init("issue-42")
        script = self.project / "tools/check"
        script.parent.mkdir()
        for path in (script, self.root / "mytool", self.root / "PRIVATE"):
            path.write_text("#!/bin/sh\n")
            path.chmod(0o700)
        for command, expected in (
            ("mytool --token PRIVATE", "Bash    mytool"),
            ("TOKEN=PRIVATE mytool", "Bash    mytool"),
            ("cd /PRIVATE && mytool 2>&1 | PRIVATE", "Bash    mytool"),
            ("# PRIVATE\ncd x\nmytool", "Bash    mytool"),
            ("for x in PRIVATE; do mytool; done", "Bash    mytool"),
            ("mytool <<'E'\nPRIVATE isn't closed\nE", "Bash    mytool"),
            ("tools/check PRIVATE", "Bash    check"),
            (f"'{script}' PRIVATE", "Bash    check"),
            ("sleep 1 >/dev/null; mytool", "Bash    mytool"),
            ("cd x && sleep 1", "Bash    sleep"),
            ("PRIVATE-value", "Bash"),
            ("cd 'PRIVATE; mytool", "Bash"),
            ("", "Bash"),
        ):
            with self.subTest(command=command):
                self.log(self.use("Bash", 1, command=command))
                result = self.dashboard([LIVE])
                line = result.stdout.splitlines()[-1]
                self.assertEqual(line.split("  ", 3)[-1], expected)
                self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        self.log(self.use("Bash", 1, command="mytool PRIVATE", description="確認"))
        self.assertIn("Bash    mytool  確認\n", self.dashboard([LIVE]).stdout)
        self.log(self.use("Bash", 1, command=["PRIVATE"]))
        self.assertIn("読み取れません", self.dashboard([LIVE]).stdout)

    def test_only_live_sessions_are_read(self):
        self.init("issue-42")
        self.log(self.use("Bash", 5), session="99999999-0000-0000-0000-000000000000")
        self.assertNotIn("最後の動き", self.dashboard([LIVE]).stdout)
        escaped = {**LIVE, "sessionId": "../any-name/*"}
        self.assertNotIn("最後の動き", self.dashboard([escaped]).stdout)

    def test_unknown_log_format_falls_back(self):
        self.init("issue-42")
        broken = self.use("Bash", 5)
        for changed in (
            {"type": "renamed"},
            {"timestamp": "PRIVATE"},
            {"timestamp": None},
            {"message": "PRIVATE"},
            {"message": {"content": [{"type": "tool_use", "name": ["PRIVATE"]}]}},
        ):
            with self.subTest(changed=changed):
                self.log({**broken, **changed}, "[]", "null")
                self.log("書きかけの行 PRIVATE", agent="new")
                result = self.dashboard([LIVE])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("PID 123  処理中", result.stdout)
                self.assertIn("#42  初回コミット前  変更 0 件\n", result.stdout)
                self.assertIn("直近の操作を読み取れません", result.stdout)
                self.assertNotIn("PRIVATE", result.stdout + result.stderr)

    def test_unreadable_operations_are_reported_despite_messages(self):
        self.init("issue-42")
        message = {**self.use("Bash", 5), "type": "user", "message": {"content": "x"}}
        self.log(message)
        result = self.dashboard([LIVE])
        self.assertIn("最後の動き", result.stdout)
        self.assertNotIn("直近の操作を読み取れません", result.stdout)
        self.log(message, {**self.use("Bash", 5), "message": "PRIVATE"})
        result = self.dashboard([LIVE])
        self.assertIn("最後の動き", result.stdout)
        self.assertIn("直近の操作を読み取れません", result.stdout)

    def test_most_recently_active_issue_comes_first(self):
        self.init("issue-7")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(
            [*git, "commit", "-q", "--allow-empty", "-m", "init"],
            cwd=self.project,
            check=True,
        )
        for number in (8, 9):
            subprocess.run(
                [
                    "git",
                    "worktree",
                    "add",
                    "-q",
                    "-b",
                    f"issue-{number}",
                    f"../{number}",
                ],
                cwd=self.project,
                check=True,
            )
        self.log(self.use("Bash", 50, "issue-8"), self.use("Bash", 5, "issue-9"))
        lines = self.dashboard([LIVE]).stdout.splitlines()
        self.assertEqual(
            [line.split()[0] for line in lines if line.startswith("  #")],
            ["#9", "#8", "#7"],
        )

    def test_watch_redraws_and_restores_terminal(self):
        for stop, code in ((signal.SIGINT, 0), (signal.SIGTERM, 143)):
            with self.subTest(stop=stop):
                self.watch_until(stop, code)

    def watch_until(self, stop, code):
        if not (self.project / ".git").exists():
            self.init("issue-42")
        self.log(self.use("Bash", 5, description="最初の操作" + "長" * 100))
        (self.root / "sessions").write_text(json.dumps([LIVE]))
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        process = subprocess.Popen(
            [DASHBOARD, "--watch", "1"],
            cwd=self.project,
            env={**self.env, "COLUMNS": "40", "LINES": "6"},
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        os.close(slave)
        self.addCleanup(process.wait)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        os.set_blocking(master, False)
        screen = ""

        def wait_for(text):
            nonlocal screen
            limit = time.monotonic() + 15
            while text not in screen:
                self.assertLess(time.monotonic(), limit, screen)
                try:
                    screen += os.read(master, 65536).decode(errors="ignore")
                except BlockingIOError:
                    time.sleep(0.05)
                except OSError:
                    self.assertIn(text, screen)

        wait_for("最初の操作")
        self.assertIn("…", screen)
        self.assertNotIn("長" * 20, screen)
        self.log(self.use("Bash", 1, description="次の操作"))
        wait_for("次の操作")
        os.killpg(process.pid, stop)
        self.assertEqual(process.wait(timeout=15), code)
        wait_for("\x1b[?1049l")
        self.assertNotIn("Traceback", screen)

    def test_watch_rejects_bad_interval_and_pipe(self):
        self.init("main")
        for value in ("0", "nan", "inf", "x"):
            self.assertEqual(self.dashboard([], "--watch", value).returncode, 2)
        self.assertEqual(self.dashboard([], "--watch").returncode, 2)
