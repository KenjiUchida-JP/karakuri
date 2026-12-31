"""知識の検索を、一時リポジトリと模擬 GitHub 応答で確認する。"""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PULL = {
    "number": 7,
    "title": "接続の再試行を直す",
    "url": "https://github.com/test/project/pull/7",
    "state": "MERGED",
    "updatedAt": "2026-01-02T03:04:05Z",
}


class TestKnowledge(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.bin = Path(temp.name) / "bin"
        self.bin.mkdir()
        self.command = self.root / ".harness/scripts/knowledge"
        self.command.parent.mkdir(parents=True)
        for name in ("knowledge", "github_state.py"):
            shutil.copy(ROOT / "core/scripts" / name, self.command.parent)
        self.env = {
            **os.environ,
            "HOME": temp.name,
            "XDG_CONFIG_HOME": temp.name,
            "GIT_CONFIG_NOSYSTEM": "1",
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
        }
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.invalid")
        self.gh()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)

    def commit(self, subject, name="app.py", text="code\n"):
        self.write(name, text)
        self.git("add", "--", name)
        self.git("commit", "-q", "-m", subject)

    def gh(self, pulls=(), issues=(), graphql=None, fail=None):
        """呼び出しを記録し、種類ごとの応答か失敗を返す模擬 gh を置く。"""
        for name, body in [
            ("pr", list(pulls)),
            ("issue", list(issues)),
            ("api", {"data": {"repository": graphql}}),
        ]:
            (self.bin / name).write_text(json.dumps(body))
        path = self.bin / "gh"
        stop = f"echo {shlex.quote(fail)} >&2; exit 1\n" if fail else ""
        path.write_text(
            '#!/bin/sh\ndir=$(dirname "$0")\nprintf "%s\\n" "$*" >> "$dir/calls"\n'
            + stop
            + 'cat "$dir/$1"\n'
        )
        path.chmod(0o700)
        (self.bin / "calls").write_text("")

    def calls(self):
        return (self.bin / "calls").read_text().splitlines()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def invoke(self, *args):
        return subprocess.run(
            [self.command, *args],
            cwd=self.command.parent,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

    def search(self, *args):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_find_only_matching_tip_and_follow_changes(self):
        self.assertEqual(
            self.search("timeout"),
            {
                "code": [],
                "skills": [],
                "history": [],
                "pulls": [],
                "issues": [],
                "tips": [],
                "github": "searched",
            },
        )
        name = "knowledge/database.md"
        tip = self.write(
            name,
            "# DB\n## 接続できない\nTimeout [42]\n## 移行が止まる\n"
            "TIMEOUT [42]\n本文は出力しない。\n",
        )
        self.assertEqual(
            self.search("timeout [42]", "移行")["tips"],
            [{"path": name, "line": 4, "title": "移行が止まる"}],
        )
        self.assertEqual(self.search("移行", "接続")["tips"], [])
        tip.write_text("## 新しい手順\n", encoding="utf-8")
        self.assertEqual(self.search("timeout")["tips"], [])

    def test_find_skill_once_by_name_or_description_without_returning_body(self):
        name = ".agents/skills/add-api/SKILL.md"
        self.write(
            name,
            "---\nname: add-api\ndescription: 新規エンドポイントを追加する。\n---\n"
            "## 追加方法\n本文は出力しない。\n## 確認方法\n",
        )
        for query in ("add-api", "エンドポイント"):
            self.assertEqual(
                self.search(query)["skills"],
                [{"path": name, "line": 1, "title": "add-api"}],
            )

    def test_topic_does_not_return_preamble_or_headings_inside_code(self):
        self.write(
            "knowledge/build.md",
            "# ビルド\n\n## 生成失敗\n```sh\n## コメント\n```\n再試行の条件\n",
        )
        for terms in [("build",), ("生成失敗", "再試行")]:
            self.assertEqual(
                self.search(*terms)["tips"],
                [{"path": "knowledge/build.md", "line": 3, "title": "生成失敗"}],
            )

    def test_unreadable_text_is_not_an_empty_result(self):
        self.write("knowledge/bad.md", "").write_bytes(b"\xff")
        result = self.invoke("失敗")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_skip_hidden_files_other_directories_and_symlinks(self):
        outside = self.write("other/SKILL.md", "outside")
        self.write("knowledge/.hidden.md", "outside")
        self.write("knowledge/nested/other.md", "outside")
        (self.root / "knowledge/link.md").symlink_to(outside)
        (self.root / ".agents/skills").mkdir(parents=True)
        (self.root / ".agents/skills/other").symlink_to(outside.parent)
        result = self.search("outside")
        self.assertEqual((result["tips"], result["skills"]), ([], []))

    def test_limit_results_and_narrow_by_topic(self):
        for n in range(6):
            self.write(f"knowledge/topic-{n}.md", "## 失敗\n対象の症状\n")
        result = self.search("症状")
        self.assertEqual(result["more"], ["tips"])
        self.assertEqual(len(result["tips"]), 5)
        narrowed = self.search("topic-5", "症状")
        self.assertNotIn("more", narrowed)
        self.assertEqual(len(narrowed["tips"]), 1)

    def test_code_and_history_are_found_before_asking_github(self):
        self.commit(
            "fix: EADDRINUSE を避ける (#7)", text="# port\n# eaddrinuse を防ぐ\n"
        )
        self.commit("docs: 無関係", "other.py")
        result = self.search("EADDRINUSE")
        self.assertEqual(result["code"], [{"path": "app.py"}])
        (found,) = result["history"]
        self.assertEqual((found["pr"], found["title"][:4]), (7, "fix:"))
        self.assertEqual(result["github"], "skipped")
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.search("eaddrinuse", "port")["code"], result["code"])
        self.assertEqual(self.search("EADDRINUSE", "--github")["github"], "searched")

    def test_github_returns_summaries_from_this_repository_only(self):
        self.gh(pulls=[{**PULL, "body": "PRIVATE"}], issues=[{**PULL, "number": 5}])
        result = self.search("接続", "repo:other/secret")
        self.assertEqual(
            result["pulls"],
            [
                {
                    "number": 7,
                    "title": PULL["title"],
                    "url": PULL["url"],
                    "state": "MERGED",
                    "updated": "2026-01-02",
                }
            ],
        )
        self.assertEqual(result["issues"][0]["number"], 5)
        self.assertNotIn("PRIVATE", json.dumps(result))
        # 語句は引用符で囲み、別リポジトリへの検索条件として解釈させない。
        for call in self.calls():
            self.assertIn('"接続" "repo:other/secret"', call)
        self.assertEqual(self.search('a" repo:x/y "b')["github"], "searched")
        self.assertIn('"a  repo:x/y  b"', self.calls()[-1])

    def test_github_failure_is_not_zero_results_and_keeps_local_ones(self):
        self.commit("最初")
        self.write("knowledge/net.md", "## 接続の失敗\n")
        self.gh(fail="PRIVATE (HTTP 401)")
        result = self.invoke("接続の失敗")
        self.assertEqual(result.returncode, 1)
        found = json.loads(result.stdout)
        self.assertEqual((found["github"], found["problem"]), ("failed", "auth"))
        self.assertNotIn("pulls", found)
        self.assertEqual(len(found["tips"]), 1)
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)

    def test_secrets_and_raw_logs_are_never_searched(self):
        for term in (
            "ghp_" + "a" * 36,
            "AKIA" + "A" * 16,
            "password=hunter2",
            "https://user:pass@example.invalid/",
            "1 行目\n2 行目",
            "x" * 101,
            " ",
        ):
            with self.subTest(term=term[:8]):
                result = self.invoke(term)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertNotIn(term.strip() or "PRIVATE", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_file_history_survives_a_rename_and_links_pull_requests(self):
        body = "".join(f"line {n}\n" for n in range(20))
        self.commit("feat: 追加", "old.py", body)
        self.git("mv", "old.py", "new.py")
        self.git("commit", "-q", "-m", "refactor: 移動")
        self.commit("無関係", "other.py")
        self.gh(
            graphql={"c0": {"prs": {"nodes": [PULL]}}, "c1": {"prs": {"nodes": [PULL]}}}
        )
        result = self.search("--file", "new.py")
        self.assertEqual(
            [item["title"] for item in result["history"]],
            ["refactor: 移動", "feat: 追加"],
        )
        self.assertEqual([item["number"] for item in result["pulls"]], [7])
        self.commit("fix: 修正 (#9)", "new.py", body + "x\n")
        self.gh()
        self.assertEqual(self.search("--file", "new.py")["github"], "skipped")
        self.assertEqual(self.invoke("--file", "missing.py").returncode, 2)
        self.assertEqual(self.invoke("--file", "../outside").returncode, 2)

    def test_issue_lists_related_items_in_the_same_repository(self):
        self.commit("fix: 修正 (#42)")
        self.commit("fix: 別件 (#421)", "other.py")
        here = {"repository": {"nameWithOwner": "test/project"}}
        there = {"repository": {"nameWithOwner": "other/project"}}
        self.gh(
            graphql={
                "nameWithOwner": "test/project",
                "issue": {
                    **PULL,
                    "number": 42,
                    "state": "CLOSED",
                    "prs": {"nodes": [{**PULL, **here}]},
                    "timelineItems": {
                        "nodes": [
                            {"source": {"__typename": "PullRequest", **PULL, **here}},
                            {
                                "source": {
                                    "__typename": "Issue",
                                    **PULL,
                                    "number": 5,
                                    **here,
                                }
                            },
                            {
                                "source": {
                                    "__typename": "Issue",
                                    **PULL,
                                    "number": 6,
                                    **there,
                                }
                            },
                        ]
                    },
                },
            }
        )
        result = self.search("--issue", "42")
        self.assertEqual([item["pr"] for item in result["history"]], [42])
        self.assertEqual([item["number"] for item in result["pulls"]], [7])
        self.assertEqual([item["number"] for item in result["issues"]], [42, 5])

    def test_git_failure_is_not_an_empty_history(self):
        shutil.rmtree(self.root / ".git")
        result = self.invoke("timeout")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")

    def test_searching_leaves_no_files_behind(self):
        self.commit("最初")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "道具")
        self.search("該当なし")
        status = subprocess.run(
            ["git", "status", "--porcelain", "--ignored"],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=True,
        )
        self.assertEqual(status.stdout, b"")


if __name__ == "__main__":
    unittest.main()
