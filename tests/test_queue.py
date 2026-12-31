"""依存関係の行き詰まり、変更箇所の重なり、進行状況の表示を確認する。"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_github_state import ROOT, connection, data, issue, page, pr, stage

# 問い合わせの種類ごとに、用意した応答だけを返す。想定外の問い合わせは失敗させる。
GH = """
import json, re, sys
from pathlib import Path
state = json.loads(Path(__file__).with_name("state").read_text())
request = " ".join(sys.argv[1:])
log = Path(__file__).with_name("calls")
repo = state["repo"]
numbers = [int(n) for n in re.findall(r"\\w+: (?:issue|pullRequest)\\(number: (\\d+)", request)]
if "files(first" in request:
    kind = "files"
    result = {f"p{n}": state["files"][str(n)] for n in numbers}
elif numbers:
    kind = "lookup"
    result = {f"i{n}": state["outside"][str(n)] for n in numbers}
elif "closed: issues" in request:
    kind, result = "counts", {"milestone": state["counts"]}
elif "states: [CLOSED]" in request:
    kind, result = "closed", state["closed"]
elif "milestone(number" in request or "issue(number: $number)" in request:
    kind, result = "items", state["items"]
elif "title=" in request:
    kind, result = "title", state["title"]
else:
    sys.exit("unexpected")
with log.open("a") as file:
    file.write(kind + "\\n")
print(json.dumps({"data": {"repository": {**repo, **result}}}))
"""


def fields(response):
    return response["data"]["repository"]


def blocked(number, *on, **changes):
    dependencies = (
        item if isinstance(item, dict) else issue(item, state="OPEN") for item in on
    )
    return issue(number, blockedBy=connection(*dependencies), **changes)


class QueueCase(unittest.TestCase):
    def run_script(
        self,
        command,
        *args,
        items,
        outside=(),
        files=None,
        total=None,
        closed=0,
        claims=(),
    ):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            gh = folder / "gh"
            gh.write_text(f"#!{sys.executable}\n" + GH)
            gh.chmod(0o700)
            single = isinstance(items, dict)
            state = {
                "repo": {
                    **fields(data()),
                    "refs": connection(*({"name": f"issue-{n}"} for n in claims)),
                },
                "items": {"issue": items}
                if single
                else {"milestone": fields(stage(items))["milestone"]},
                "closed": {"milestone": fields(stage([]))["milestone"]},
                "title": {"milestones": page([{"number": 9, "title": "商品検索"}])},
                "outside": {item["number"]: item for item in outside},
                "files": files or {},
                "counts": {
                    "title": "商品検索",
                    "total": {"totalCount": total or len(items)},
                    "closed": {"totalCount": closed},
                },
            }
            (folder / "state").write_text(json.dumps(state))
            result = subprocess.run(
                [ROOT / "core/scripts" / command, *args],
                check=False,
                cwd=directory,
                env={**os.environ, "PATH": directory + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                timeout=15,
            )
            calls = folder / "calls"
            self.calls = calls.read_text().split() if calls.exists() else []
            return result

    def next(self, items, *args, **options):
        target = [] if isinstance(items, dict) else ["--milestone-number", "9"]
        if isinstance(items, dict):
            target = ["--issue", str(items["number"])]
        result = self.run_script("next", *target, *args, items=items, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


class TestDeadlocks(QueueCase):
    def test_cycle_names_every_issue_in_order(self):
        queue = self.next(
            [blocked(12, 15), blocked(15, 18), blocked(18, 12), issue(20)]
        )
        self.assertEqual(
            queue["deadlocks"],
            [{"reason": "dependency_cycle", "issues": [12, 15, 18, 12]}],
        )
        self.assertEqual(
            queue["reasons"], dict.fromkeys(("12", "15", "18"), "dependency_cycle")
        )
        self.assertEqual(queue["ready"], [20])
        self.assertNotIn("stalled", queue)
        self.assertEqual(self.calls, ["items", "closed"])

    def test_separate_cycles_and_followers_are_told_apart(self):
        queue = self.next(
            [blocked(1, 2), blocked(2, 1), blocked(3, 4), blocked(4, 3), blocked(5, 1)]
        )
        self.assertEqual(
            [item["issues"] for item in queue["deadlocks"]], [[1, 2, 1], [3, 4, 3]]
        )
        self.assertEqual(queue["reasons"]["5"], "dependency")
        self.assertTrue(queue["stalled"])

    def test_self_dependency(self):
        queue = self.next([blocked(12, 12)])
        self.assertEqual(
            queue["deadlocks"], [{"reason": "self_dependency", "issues": [12, 12]}]
        )
        self.assertEqual(queue["reasons"], {"12": "self_dependency"})

    def test_cycle_outside_the_milestone_is_followed(self):
        outside = [blocked(30, 31), blocked(31, 12)]
        queue = self.next([blocked(12, 30)], outside=outside)
        self.assertEqual(queue["deadlocks"][0]["issues"], [12, 30, 31, 12])
        single = self.next(blocked(12, 30), outside=outside)
        self.assertEqual(single["deadlocks"], queue["deadlocks"])
        self.assertEqual(self.calls, ["items", "lookup", "lookup"])

    def test_chain_without_a_cycle(self):
        queue = self.next([issue(1), blocked(2, 1), blocked(3, 1, 2)])
        self.assertNotIn("deadlocks", queue)
        self.assertNotIn("cycles_unverified", queue)

    def test_missing_information_is_not_reported_as_no_cycle(self):
        partial = blocked(30, 31)
        partial["blockedBy"]["totalCount"] = 51
        queue = self.next([blocked(12, 30)], outside=[partial, issue(31)])
        self.assertEqual(queue["cycles_unverified"], [30])

    def test_closed_dependency_without_a_merge_is_named(self):
        closed = issue(10, state="CLOSED")
        abandoned = issue(11, state="CLOSED", prs=connection(pr(state="CLOSED")))
        merged = issue(13, state="CLOSED", prs=connection(pr(state="MERGED")))
        queue = self.next([blocked(20, closed), blocked(21, abandoned, merged)])
        self.assertEqual(
            queue["reasons"], dict.fromkeys(("20", "21"), "dependency_unmerged")
        )
        self.assertEqual(queue["dependencies"], {"20": [10], "21": [11]})
        self.assertTrue(queue["stalled"])

    def test_external_dependency_is_named(self):
        elsewhere = issue(5, repository={"nameWithOwner": "other/project"})
        queue = self.next([blocked(20, elsewhere)])
        self.assertEqual(queue["reasons"], {"20": "external_dependency"})
        self.assertEqual(queue["dependencies"], {"20": ["other/project#5"]})

    def test_waiting_for_people_or_workers_is_not_stalled(self):
        for items, args in [
            ([issue(1, prs=connection(pr(ci="PENDING"))), blocked(2, 1)], ()),
            ([issue(1), blocked(2, 1)], ("--running", "1")),
            ([], ()),
        ]:
            self.assertNotIn("stalled", self.next(items, *args))
        held = issue(1, labels=connection({"name": "要判断"}))
        self.assertTrue(self.next([held])["stalled"])


class TestOverlaps(QueueCase):
    def files(self, *paths, total=None):
        nodes = [{"path": path} for path in paths]
        return {"files": {"totalCount": total or len(nodes), "nodes": nodes}}

    def test_open_pull_requests_touching_the_same_files_are_paired(self):
        items = [
            issue(1, prs=connection(pr(number=101, isDraft=True))),
            issue(2, prs=connection(pr(number=102))),
            issue(3, prs=connection(pr(number=103))),
            issue(4),
        ]
        queue = self.next(
            items,
            "--running",
            "1",
            files={
                "101": self.files("db/schema.sql", "a.py"),
                "102": self.files("db/schema.sql", "b.py"),
                "103": self.files("c.py", total=101),
            },
        )
        self.assertEqual(
            queue["overlaps"],
            [{"issues": [1, 2], "count": 1, "paths": ["db/schema.sql"]}],
        )
        self.assertEqual(queue["overlaps_unverified"], [3])
        self.assertEqual(queue["ready"], [4])

    def test_independent_or_single_work_needs_no_extra_output(self):
        items = [issue(1, prs=connection(pr(number=101))), issue(2)]
        self.assertNotIn("overlaps", self.next(items))
        self.assertNotIn("files", self.calls)
        items.append(issue(3, prs=connection(pr(number=103))))
        queue = self.next(
            items, files={"101": self.files("a.py"), "103": self.files("b.py")}
        )
        self.assertNotIn("overlaps", queue)


class TestProgress(QueueCase):
    def progress(self, items, *args, **options):
        result = self.run_script(
            "progress", "--milestone", "商品検索", *args, items=items, **options
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return re.sub(r" {2,}", " ", result.stdout)

    def test_counts_and_blockers_come_from_github(self):
        items = [
            issue(1),
            issue(2, prs=connection(pr(number=102, isDraft=True))),
            issue(3, prs=connection(pr(number=103, reviewDecision="REVIEW_REQUIRED"))),
            issue(4, prs=connection(pr(number=104))),
            issue(5, title="認証方式", labels=connection({"name": "要判断"})),
            blocked(6, 1),
            blocked(7, 8),
            blocked(8, 7),
        ]
        empty = {"files": {"totalCount": 0, "nodes": []}}
        files = dict.fromkeys(("102", "103", "104"), empty)
        output = self.progress(items, files=files, total=15, closed=7)
        for line in (
            "商品検索",
            "クローズ済み 7 / 15",
            "実行中 未確認",
            "着手可能 1",
            "再開可能 1",
            "依存待ち 3",
            "レビュー待ち 1",
            "マージ待ち 1",
            "判断待ち 1",
            "・#5 認証方式: ユーザーの判断が必要",
            "・#6 作業 6: 先行 Issue のマージ待ち（#1）",
            "・依存関係の循環: #7 → #8 → #7",
        ):
            self.assertIn(line, output)
        self.assertNotIn("要判断", output)

    def test_running_is_shown_only_when_the_coordinator_reports_it(self):
        output = self.progress([issue(1), issue(2)], "--running", "2")
        self.assertIn("実行中 1", output)
        self.assertIn("着手可能 1", output)
        self.assertNotIn("進行を妨げている問題", output)

    def test_claims_are_counted_without_calling_them_running(self):
        output = self.progress([issue(1), issue(2)], claims=[1])
        self.assertIn("実行中 未確認（担当権あり 1）", output)
        self.assertIn("着手可能 1", output)

    def test_failure_is_not_shown_as_empty_progress(self):
        result = self.run_script("progress", "--milestone", "存在しない", items=[])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_control_characters_in_titles_are_not_printed(self):
        held = issue(1, title="a\x1b[31m\nb", labels=connection({"name": "要判断"}))
        self.assertIn("・#1 a [31m b: ", self.progress([held]))


if __name__ == "__main__":
    unittest.main()
