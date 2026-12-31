"""一時的な作業ツリーで知識の検索と更新を確認する。"""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class TestKnowledge(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.command = self.root / ".harness/scripts/knowledge"
        self.command.parent.mkdir(parents=True)
        shutil.copy(
            Path(__file__).resolve().parents[1] / "core/scripts/knowledge", self.command
        )

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def search(self, *terms):
        result = subprocess.run(
            [self.command, *terms],
            cwd=self.command.parent,
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        return json.loads(result.stdout)

    def test_start_empty_then_find_only_matching_tip_and_follow_changes(self):
        empty = {"matches": [], "more": False}
        self.assertEqual(self.search("timeout"), empty)
        name = "knowledge/database.md"
        tip = self.write(
            name,
            "# DB\n## 接続できない\nTimeout [42]\n## 移行が止まる\n"
            "TIMEOUT [42]\n本文は出力しない。\n",
        )
        self.assertEqual(
            self.search("timeout [42]", "移行"),
            {
                "matches": [{"path": name, "line": 4, "title": "移行が止まる"}],
                "more": False,
            },
        )
        self.assertEqual(self.search("移行", "接続"), empty)
        tip.write_text("## 新しい手順\n", encoding="utf-8")
        self.assertEqual(self.search("timeout"), empty)

    def test_find_skill_once_by_name_or_description_without_returning_body(self):
        name = ".agents/skills/add-api/SKILL.md"
        self.write(
            name,
            "---\nname: add-api\ndescription: 新規エンドポイントを追加する。\n---\n"
            "## 追加方法\n本文は出力しない。\n## 確認方法\n",
        )
        for query in ("add-api", "エンドポイント"):
            self.assertEqual(
                self.search(query)["matches"],
                [{"path": name, "line": 1, "title": "add-api"}],
            )

    def test_topic_does_not_return_preamble_or_headings_inside_code(self):
        self.write(
            "knowledge/build.md",
            "# ビルド\n\n## 生成失敗\n```sh\n## コメント\n```\n再試行の条件\n",
        )
        for terms in [("build",), ("生成失敗", "再試行")]:
            self.assertEqual(
                self.search(*terms)["matches"],
                [{"path": "knowledge/build.md", "line": 3, "title": "生成失敗"}],
            )

    def test_unreadable_text_is_not_an_empty_result(self):
        self.write("knowledge/bad.md", "").write_bytes(b"\xff")
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.search("失敗")
        self.assertEqual(error.exception.stdout, "")

    def test_skip_hidden_files_other_directories_and_symlinks(self):
        outside = self.write("other/SKILL.md", "outside")
        self.write("knowledge/.hidden.md", "outside")
        self.write("knowledge/nested/other.md", "outside")
        (self.root / "knowledge/link.md").symlink_to(outside)
        (self.root / ".agents/skills").mkdir(parents=True)
        (self.root / ".agents/skills/other").symlink_to(outside.parent)
        self.assertEqual(self.search("outside")["matches"], [])

    def test_limit_results_and_narrow_by_topic(self):
        for n in range(11):
            self.write(f"knowledge/topic-{n}.md", "## 失敗\n対象の症状\n")
        result = self.search("症状")
        self.assertTrue(result["more"])
        self.assertEqual(len(result["matches"]), 10)
        narrowed = self.search("topic-10", "症状")
        self.assertFalse(narrowed["more"])
        self.assertEqual(len(narrowed["matches"]), 1)
