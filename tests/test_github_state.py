"""進行判定と CLI の回帰テスト。GitHub への接続は行わない。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.scripts.github_state import classify

ROOT = Path(__file__).resolve().parents[1]
REPO = {"nameWithOwner": "test/project", "defaultBranchRef": {"name": "trunk"}}


def connection(*nodes):
    return {"totalCount": len(nodes), "nodes": list(nodes)}


def page(nodes, more=False):
    return {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": "next"}}


def data(**fields):
    return {"data": {"repository": {**REPO, "refs": connection(), **fields}}}


def stage(nodes, more=False, state="OPEN", number=9):
    for node in nodes:
        node["milestone"] = {"number": number, "state": state}
    return data(milestone={"state": state, "issues": page(nodes, more)})


def issue(number=42, **changes):
    return {
        "number": number,
        "title": f"作業 {number}",
        "state": "OPEN",
        "milestone": None,
        "repository": REPO,
        "labels": connection(),
        "prs": connection(),
        "blockedBy": connection(),
        **changes,
    }


def pr(ci="SUCCESS", **changes):
    commit = {"oid": "abc", "statusCheckRollup": {"state": ci} if ci else None}
    return {
        "number": 58,
        "state": "OPEN",
        "repository": REPO,
        "baseRefName": "trunk",
        "headRefOid": "abc",
        "isCrossRepository": False,
        "isDraft": False,
        "reviewDecision": None,
        "mergeStateStatus": "CLEAN",
        "commits": {"nodes": [{"commit": commit}]},
        **changes,
    }


class TestStatus(unittest.TestCase):
    def test_conflicting_difficulties_never_override_holds_or_allow_merge(self):
        labels = [{"name": "軽い"}, {"name": "難しい"}]
        for extra, expected in [
            ([], "difficulty_conflict"),
            ([{"name": "要計画"}], "followup"),
            ([{"name": "要計画"}, {"name": "要判断"}], "decision"),
        ]:
            item = issue(prs=connection(pr()), labels=connection(*labels, *extra))
            result = classify(REPO, item)
            self.assertEqual(result.get("reason", result["status"]), expected)
            if expected != "followup":
                self.assertEqual(result["status"], "blocked")

    def test_pending_plan_holds_merge_and_respects_user_decisions(self):
        data = issue(prs=connection(pr()), labels=connection({"name": "要計画"}))
        self.assertEqual(classify(REPO, data), {"issue": 42, "status": "followup"})
        data["labels"] = connection({"name": "要計画"}, {"name": "要判断"})
        self.assertEqual(classify(REPO, data)["reason"], "decision")
        data["labels"] = connection()
        self.assertEqual(classify(REPO, data)["status"], "waiting_merge")

    def test_only_a_closed_dependency_merged_into_default_unblocks(self):
        for state, links, expected in [
            ("OPEN", [], "blocked"),
            ("CLOSED", [], "blocked"),
            ("CLOSED", [pr(state="CLOSED")], "blocked"),
            ("CLOSED", [pr(state="MERGED", baseRefName="dev")], "blocked"),
            (
                "CLOSED",
                [pr(state="MERGED", repository={"nameWithOwner": "elsewhere"})],
                "blocked",
            ),
            ("OPEN", [pr(state="MERGED")], "blocked"),
            ("CLOSED", [pr(state="MERGED")], "ready"),
        ]:
            with self.subTest(state=state, expected=expected):
                dependency = issue(10, state=state, prs=connection(*links))
                result = classify(REPO, issue(blockedBy=connection(dependency)))
                self.assertEqual(result["status"], expected)

    def test_pr_states(self):
        cases: list[tuple[dict[str, object], str]] = [
            ({}, "waiting_merge"),
            ({"isDraft": True}, "resume"),
            ({"ci": "FAILURE"}, "resume"),
            ({"reviewDecision": "CHANGES_REQUESTED"}, "resume"),
            ({"mergeStateStatus": "DIRTY"}, "resume"),
            ({"mergeStateStatus": "BLOCKED"}, "waiting_checks"),
            ({"mergeStateStatus": "UNKNOWN"}, "waiting_checks"),
            ({"reviewDecision": "REVIEW_REQUIRED"}, "waiting_checks"),
            ({"ci": "PENDING"}, "waiting_checks"),
            ({"ci": None}, "waiting_checks"),
            ({"headRefOid": "changed"}, "blocked"),
            ({"isCrossRepository": True}, "blocked"),
            ({"baseRefName": "other"}, "blocked"),
            ({"state": "MERGED"}, "blocked"),
        ]
        for change, expected in cases:
            with self.subTest(change=change):
                data = issue(prs=connection(pr(**change)))
                self.assertEqual(classify(REPO, data)["status"], expected)

    def test_checks_and_draft_are_told_apart(self):
        cases: list[tuple[dict[str, object], str, str]] = [
            ({"ci": "PENDING", "isDraft": True}, "waiting_checks", "ci_running"),
            ({"ci": "PENDING"}, "waiting_checks", "ci_running"),
            ({"ci": None, "isDraft": True}, "resume", "ci_missing"),
            ({"ci": "EXPECTED", "isDraft": True}, "resume", "ci_missing"),
            ({"ci": None}, "waiting_checks", "ci_missing"),
            ({"isDraft": True}, "resume", "draft"),
            ({"ci": "FAILURE", "isDraft": True}, "resume", "ci_failed"),
            (
                {"ci": "PENDING", "reviewDecision": "CHANGES_REQUESTED"},
                "resume",
                "changes_requested",
            ),
            ({"ci": "PENDING", "mergeStateStatus": "DIRTY"}, "resume", "conflict"),
            ({"mergeStateStatus": "BEHIND"}, "resume", "behind"),
            ({"reviewDecision": "REVIEW_REQUIRED"}, "waiting_checks", "approval"),
            ({"mergeStateStatus": "BLOCKED"}, "waiting_checks", "merge_blocked"),
        ]
        for change, status, reason in cases:
            with self.subTest(change=change):
                result = classify(REPO, issue(prs=connection(pr(**change))))
                self.assertEqual((result["status"], result["reason"]), (status, reason))
        self.assertNotIn("reason", classify(REPO, issue(prs=connection(pr()))))

    def test_moved_or_closed_milestone_stops_work_and_merge(self):
        for milestone, reason in [
            ({"number": 9, "state": "OPEN"}, None),
            ({"number": 10, "state": "OPEN"}, "milestone_changed"),
            (None, "milestone_changed"),
            ({"number": 9, "state": "CLOSED"}, "milestone_closed"),
        ]:
            for links, expected in [([], "ready"), ([pr()], "waiting_merge")]:
                with self.subTest(milestone=milestone, expected=expected):
                    item = issue(milestone=milestone, prs=connection(*links))
                    result = classify(REPO, item, 9)
                    self.assertEqual(result.get("reason"), reason)
                    self.assertEqual(
                        result["status"], "blocked" if reason else expected
                    )
                    # Issue を直接指定した場合は Milestone の所属に左右されない。
                    self.assertEqual(classify(REPO, item)["status"], expected)

    def test_closed_issue_keeps_unplanned_work(self):
        done = issue(state="CLOSED", prs=connection(pr(state="MERGED")))
        self.assertEqual(classify(REPO, done)["status"], "merged")
        done["labels"] = connection({"name": "要計画"})
        self.assertEqual(classify(REPO, done)["status"], "followup")
        done["labels"] = connection({"name": "要計画"}, {"name": "要判断"})
        self.assertEqual(classify(REPO, done)["reason"], "decision")

    def test_uncertain_and_completed_states(self):
        for data, expected in [
            (issue(labels=connection({"name": "要判断"})), "blocked"),
            (issue(prs=connection(pr(), pr(number=59))), "blocked"),
            (issue(prs=None), "blocked"),
            (issue(labels={"nodes": [], "totalCount": 101}), "blocked"),
            (
                issue(
                    blockedBy=connection(
                        issue(repository={"nameWithOwner": "external"})
                    )
                ),
                "blocked",
            ),
            (issue(state="CLOSED"), "closed"),
            (issue(state="CLOSED", prs=connection(pr(state="MERGED"))), "merged"),
        ]:
            with self.subTest(expected=expected):
                self.assertEqual(classify(REPO, data)["status"], expected)


class TestCli(unittest.TestCase):
    def test_commands_prefer_uv_and_run_without_it(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "python3").symlink_to(sys.executable)
            for use_uv in (False, True):
                if use_uv:
                    uv = folder / "uv"
                    uv.write_text(
                        '#!/bin/sh\n[ "$1 $2 $3 $4 $5" = "run --no-project --offline python -B" ] || exit 1\n'
                        "exit 42\n"
                    )
                    uv.chmod(0o700)
                for command in (
                    "claim",
                    "next",
                    "progress",
                    "status",
                    "check-setup",
                    "dashboard",
                    "doctor",
                    "report",
                    "route",
                    "knowledge",
                    "sync-skills",
                ):
                    with self.subTest(command=command, use_uv=use_uv):
                        result = subprocess.run(
                            [ROOT / "core/scripts" / command, "--help"],
                            cwd=directory,
                            env={**os.environ, "PATH": directory},
                            capture_output=True,
                            text=True,
                            check=False,
                            timeout=15,
                        )
                        self.assertEqual(
                            result.returncode, 42 if use_uv else 0, result.stderr
                        )
                        if not use_uv:
                            self.assertIn("--help", result.stdout)

    def invoke(self, command, *args, responses):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            gh = folder / "gh"
            gh.write_text(
                '#!/bin/sh\nset -eu\n[ "$1 $2" = "api graphql" ]\n'
                'case "$*" in *"cursor=next"*) suffix=2;; *) suffix=1;; esac\n'
                'case "$*" in\n'
                '*"title="*) prefix=title;;\n'
                '*"states: [CLOSED]"*) prefix=closed;;\n'
                '*"first: 50, includeClosedPrs"*) prefix=prs;;\n'
                "*) prefix=items;;\nesac\n"
                'cat "$(dirname "$0")/$prefix$suffix"\n'
            )
            gh.chmod(0o700)
            for key, response in {"closed1": stage([]), **responses}.items():
                (folder / key).write_text(json.dumps(response))
            return subprocess.run(
                [ROOT / "core/scripts" / command, *args],
                check=False,
                cwd=directory,
                env={**os.environ, "PATH": directory + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                timeout=15,
            )

    def test_milestone_pages_and_active_workers(self):
        result = self.invoke(
            "next",
            "--milestone",
            "初回 リリース",
            "--running",
            "2",
            responses={
                "title1": data(
                    milestones=page([{"number": 8, "title": "初回 リリース候補"}], True)
                ),
                "title2": data(
                    milestones=page([{"number": 9, "title": "初回 リリース"}])
                ),
                "items1": stage(
                    [issue(1, labels=connection({"name": "軽い"})), issue(2)], True
                ),
                "items2": stage(
                    [
                        issue(3, prs=connection(pr())),
                        issue(4, blockedBy=connection(issue(1))),
                        issue(
                            5,
                            prs=connection(pr(isDraft=True)),
                            labels=connection({"name": "難しい"}),
                        ),
                        issue(6, prs=connection(pr(ci=None))),
                    ]
                ),
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "milestone": 9,
                "ready": [1],
                "running": [2],
                "waiting_merge": [3],
                "blocked": [4],
                "dependencies": {"4": [1]},
                "difficulty": {"1": "軽い", "3": "標準", "5": "難しい"},
                "resume": [5],
                "waiting_checks": [6],
                "reasons": {"4": "dependency", "5": "draft", "6": "ci_missing"},
                "titles": {"1": "作業 1", "2": "作業 2", "5": "作業 5"},
            },
        )

    def test_difficulty_survives_restart_without_exposing_unrelated_labels(self):
        for labels, expected in [
            (["model=PRIVATE"], "標準"),
            (["標準"], "標準"),
            (["難しい"], "難しい"),
        ]:
            item = issue(labels=connection(*({"name": name} for name in labels)))
            for command, args in [("status", ["42"]), ("next", ["--issue", "42"])]:
                result = self.invoke(
                    command, *args, responses={"items1": data(issue=item)}
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("PRIVATE", result.stdout)
                self.assertEqual(
                    json.loads(result.stdout)["difficulty"],
                    expected if command == "status" else {"42": expected},
                )

    def test_planner_handoff_and_new_prerequisite(self):
        def queue(*nodes, running=()):
            result = self.invoke(
                "next",
                "--milestone",
                "購入",
                *running,
                responses={
                    "title1": data(milestones=page([{"number": 1, "title": "購入"}])),
                    "items1": stage(nodes, number=1),
                },
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        source = issue(4, labels=connection({"name": "要計画"}))
        single = self.invoke(
            "next", "--issue", "4", responses={"items1": data(issue=source)}
        )
        self.assertEqual(json.loads(single.stdout)["followup"], [4])
        active = queue(source, running=("--running", "4"))
        self.assertEqual(active["running"], [4])
        self.assertNotIn("followup", active)
        pending = queue(source, issue(5))
        self.assertEqual(pending["followup"], [4])
        self.assertEqual(pending["ready"], [5])

        prerequisite = issue(6)
        source = issue(4, blockedBy=connection(prerequisite))
        planned = queue(source, prerequisite)
        self.assertEqual(planned["ready"], [6])
        self.assertEqual(planned["dependencies"], {"4": [6]})
        prerequisite.update(state="CLOSED", prs=connection(pr(state="MERGED")))
        self.assertEqual(queue(source)["ready"], [4])
        finished = queue()
        self.assertEqual(finished.pop("milestone"), 1)
        self.assertFalse(any(finished.values()))

    def test_milestone_number_finds_closed_followups_and_departed_work(self):
        leftover = issue(
            4,
            state="CLOSED",
            labels=connection({"name": "要計画"}),
            prs=connection(pr(state="MERGED")),
        )
        result = self.invoke(
            "next",
            "--milestone-number",
            "9",
            "--running",
            "5",
            "42",
            responses={
                "items1": stage([issue(5)]),
                "closed1": stage([leftover]),
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        queue = json.loads(result.stdout)
        self.assertEqual(queue["milestone"], 9)
        self.assertEqual(queue["followup"], [4])
        self.assertEqual(queue["running"], [5])
        self.assertEqual(queue["unlisted"], [42])

    def test_closed_or_missing_milestone_is_an_error(self):
        for response in [stage([], state="CLOSED"), data(milestone=None)]:
            result = self.invoke(
                "next", "--milestone-number", "9", responses={"items1": response}
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertIn("Milestone", result.stderr)

    def test_status_rechecks_membership_before_merge(self):
        moved = issue(milestone={"number": 10, "state": "OPEN"}, prs=connection(pr()))
        result = self.invoke(
            "status",
            "42",
            "--milestone-number",
            "9",
            responses={"items1": data(issue=moved)},
        )
        self.assertEqual(json.loads(result.stdout)["reason"], "milestone_changed")

    def test_more_than_ten_prs_are_fetched_only_when_needed(self):
        closed = [pr(number=n, state="CLOSED") for n in range(1, 12)]
        partial = {"totalCount": 12, "nodes": closed[:10]}
        rest = page([*closed[:10], closed[10]], True)
        last = page([pr()])
        responses = {
            "prs1": data(issue={"prs": rest}),
            "prs2": data(issue={"prs": last}),
        }
        result = self.invoke(
            "status",
            "42",
            responses={"items1": data(issue=issue(prs=partial)), **responses},
        )
        self.assertEqual(json.loads(result.stdout)["status"], "waiting_merge")

        responses["prs2"] = data(issue={"prs": page([pr(state="MERGED")])})
        dependency = issue(10, state="CLOSED", prs=partial)
        item = issue(blockedBy=connection(dependency))
        result = self.invoke(
            "status", "42", responses={"items1": data(issue=item), **responses}
        )
        self.assertEqual(json.loads(result.stdout)["status"], "ready")

    def test_single_issue_minimal_output(self):
        item = issue(prs=connection(pr()), body="PRIVATE")
        responses = {"items1": data(issue=item)}
        for command, args in [("status", ["42"]), ("next", ["--issue", "42"])]:
            result = self.invoke(command, *args, responses=responses)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("PRIVATE", result.stdout)
            output = json.loads(result.stdout)
            if command == "status":
                self.assertEqual(
                    (output["pr"], output["head"], output["ci"]), (58, "abc", "SUCCESS")
                )
            else:
                self.assertEqual(output["waiting_merge"], [42])

    def test_api_failures_do_not_look_like_an_empty_queue(self):
        for responses in [
            {},
            {"items1": {"errors": [{"message": "PRIVATE"}]}},
            {"items1": {"data": {"repository": None}}},
        ]:
            result = self.invoke("next", "--issue", "1", responses=responses)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("PRIVATE", result.stderr)


class TestPromotion(unittest.TestCase):
    def promote(self, before, after, *args):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for filename, item in [("before", before), ("after", after)]:
                (folder / filename).write_text(json.dumps(data(issue=item)))
            gh = folder / "gh"
            gh.write_text("""#!/bin/sh
set -eu
case "$1 $2" in
    "api graphql")
        if test -f edit; then cat after; else cat before; fi ;;
    "issue edit")
        test ! -f edit
        echo "$*" > edit ;;
    *) exit 1 ;;
esac
""")
            gh.chmod(0o700)
            result = subprocess.run(
                [ROOT / "core/scripts/route", "claude", *args, "--apply", "42"],
                check=False,
                cwd=directory,
                env={**os.environ, "PATH": directory + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                timeout=15,
            )
            edit = folder / "edit"
            return result, edit.read_text().strip() if edit.exists() else None

    def test_update_one_label_and_verify_github(self):
        for original, level, target, removed in [
            (connection({"name": "軽い"}), "軽い", "標準", " --remove-label 軽い"),
            (connection(), "標準", "難しい", ""),
        ]:
            draft = connection(pr(isDraft=True))
            result, edit = self.promote(
                issue(labels=original, prs=draft),
                issue(labels=connection({"name": target}), prs=draft),
                level,
                "--escalate",
                "stuck",
                "--ceiling",
                "難しい",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(edit, f"issue edit 42 --add-label {target}{removed}")
            self.assertEqual(json.loads(result.stdout)["status"], "promoted")

    def test_running_checks_on_a_draft_do_not_prevent_escalation(self):
        draft = connection(pr(ci="PENDING", isDraft=True))
        result, _ = self.promote(
            issue(prs=draft),
            issue(labels=connection({"name": "難しい"}), prs=draft),
            "標準",
            "--escalate",
            "stuck",
            "--ceiling",
            "難しい",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_membership_is_checked_before_and_after_escalation(self):
        def item(number, *labels):
            return issue(
                milestone={"number": number, "state": "OPEN"},
                labels=connection(*({"name": name} for name in labels)),
            )

        args = (
            "標準",
            "--escalate",
            "stuck",
            "--ceiling",
            "難しい",
            "--milestone-number",
            "9",
        )
        result, edit = self.promote(item(9), item(9, "難しい"), *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(edit)
        result, edit = self.promote(item(10), item(10, "難しい"), *args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(edit)
        result, edit = self.promote(item(9), item(10, "難しい"), *args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_never_edit_stale_blocked_or_unapproved_work(self):
        for before in [
            issue(labels=connection({"name": "要判断"})),
            issue(labels=connection({"name": "要計画"})),
            issue(labels=connection({"name": "難しい"})),
            issue(blockedBy=connection(issue(10))),
            issue(prs=connection(pr())),
            issue(prs=connection(pr(ci="FAILURE"))),
            issue(prs=connection(pr(ci="PENDING"))),
            issue(state="CLOSED"),
            issue(23),
        ]:
            result, edit = self.promote(
                before,
                before,
                "標準",
                "--escalate",
                "review",
                "--ceiling",
                "難しい",
            )
            self.assertIsNone(edit)
            self.assertNotEqual(result.returncode, 0)
        result, edit = self.promote(issue(), issue(), "標準", "--escalate", "stuck")
        self.assertIsNone(edit)
        self.assertEqual(json.loads(result.stdout)["status"], "decision")

    def test_an_unconfirmed_edit_is_not_a_success(self):
        for after in [
            issue(),
            issue(
                labels=connection({"name": "難しい"}), prs=connection(pr(isDraft=True))
            ),
        ]:
            result, edit = self.promote(
                issue(), after, "標準", "--escalate", "stuck", "--ceiling", "難しい"
            )
            self.assertIsNotNone(edit)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
