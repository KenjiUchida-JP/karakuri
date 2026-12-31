"""一時リポジトリで導入後の追従、競合、マージ直前の判定を確認する。"""

import json

from test_github_state import connection, issue, pr
from test_setup import InstalledProject

RULES = [
    {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
    {
        "type": "required_status_checks",
        "parameters": {
            "strict_required_status_checks_policy": True,
            "required_status_checks": [{"context": "test"}],
        },
    },
]


def commits(*contexts, **changes):
    rollup = {"contexts": {**connection(*contexts), **changes}}
    return {"nodes": [{"commit": {"statusCheckRollup": rollup}}]}


class TestBranches(InstalledProject):
    def prepare(self, same_line=True):
        self.file = self.project / "feature"
        self.file.write_text("original\n")
        self.commit(".")
        self.git("switch", "-c", "develop")
        self.git("remote", "add", "origin", ".")
        worker = self.project.with_name("worker")
        self.git("worktree", "add", "-b", "issue-42", str(worker))
        self.file.write_text("first\n")
        self.commit("feature")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.project = worker
        target = "feature" if same_line else "another"
        (worker / target).write_text("second\n")
        self.commit(target)
        self.head = self.git("rev-parse", "HEAD").strip()
        self.git("fetch", "origin")
        self.bin = worker.parent / "bin"
        self.bin.mkdir()
        self.env["PATH"] = str(self.bin) + ":" + self.env["PATH"]
        gh = self.bin / "gh"
        gh.write_text(
            '#!/bin/sh\ndir=$(dirname "$0")\n'
            'case "$*" in\n'
            '"api repos/"*) [ -f "$dir/rules" ] || { echo "HTTP 403" >&2; exit 1; }\n'
            '    cat "$dir/rules" ;;\n'
            '*"reviewThreads"*) cat "$dir/merge" ;;\n'
            '*) cat "$dir/response" ;;\n'
            "esac\n"
        )
        gh.chmod(0o700)

    def status(
        self,
        default="develop",
        branch="issue-42",
        verified=None,
        base=None,
        rules=RULES,
        merge=None,
        **changes,
    ):
        request = pr(baseRefName=default, headRefName=branch)
        request["headRefOid"] = self.head
        request["commits"]["nodes"][0]["commit"]["oid"] = self.head
        request.update(changes)
        repo = {
            "nameWithOwner": "test/project",
            "defaultBranchRef": {"name": default, "target": {"oid": self.base}},
        }
        final = {
            "ref": {"branchProtectionRule": None, "refUpdateRule": None},
            "pullRequest": {
                "headRefOid": self.head,
                "reviewThreads": connection({"isResolved": True}),
                "commits": commits({"name": "test", "conclusion": "SUCCESS"}),
            },
            **(merge or {}),
        }
        for name, body in [
            ("response", {**repo, "issue": issue(prs=connection(request))}),
            ("merge", {**repo, **final}),
        ]:
            text = json.dumps({"data": {"repository": body}})
            (self.bin / name).write_text(text)
        (self.bin / "rules").unlink(missing_ok=True)
        if rules is not None:
            (self.bin / "rules").write_text(json.dumps(rules))
        response = self.run_command(
            ".harness/scripts/status",
            "42",
            "--check-merge",
            verified or self.head,
            base or self.base,
            check=False,
        )
        result = json.loads(response.stdout)
        # 終了値だけでも、条件を満たさない PR のマージを止められる。
        self.assertEqual(response.returncode == 0, result["status"] == "waiting_merge")
        return result

    def sync(self, number="42", head=None, base=None):
        return self.run_command(
            ".harness/scripts/sync-branch",
            number,
            head or self.head,
            base or self.base,
            check=False,
        )

    def test_clean_pr_can_be_behind_then_conflict_and_recover(self):
        self.prepare()
        result = self.status()
        self.assertEqual((result["status"], result["reason"]), ("resume", "behind"))
        self.assertEqual(result["base"], self.base)
        self.assertEqual(self.status(mergeStateStatus="DIRTY")["reason"], "conflict")
        self.assertEqual(self.sync().returncode, 1)
        self.assertEqual(
            self.git("diff", "--name-only", "--diff-filter=U"), "feature\n"
        )
        self.assertEqual(self.sync().returncode, 2)
        (self.project / "feature").write_text("first\nsecond\n")
        self.commit("feature")
        self.head = self.git("rev-parse", "HEAD").strip()
        self.git("fetch", "origin")
        self.assertEqual(self.status()["status"], "waiting_merge")
        self.assertEqual(self.status(isDraft=True)["reason"], "draft")
        self.assertEqual(self.file.read_text(), "first\n")
        self.assertEqual(self.git("rev-parse", "develop").strip(), self.base)

    def test_sync_preserves_work_and_stops_before_commit(self):
        self.prepare(same_line=False)
        for options in ({"number": "43"}, {"head": self.base}, {"base": self.head}):
            self.assertEqual(self.sync(**options).returncode, 2)
        extra = self.project / "untracked"
        extra.write_text("keep")
        self.assertEqual(self.sync().returncode, 2)
        self.assertEqual(extra.read_text(), "keep")
        extra.unlink()
        self.assertEqual(self.sync().returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.head)
        self.assertEqual(self.git("rev-parse", "MERGE_HEAD").strip(), self.base)
        self.assertEqual((self.project / "feature").read_text(), "first\n")

    def test_reject_wrong_branch_unverified_head_or_missing_history(self):
        self.prepare()
        self.assertEqual(self.status(default="main")["reason"], "manual_merge")
        self.assertEqual(self.status(branch="hotfix-42")["reason"], "check_pr")
        self.assertEqual(self.status(baseRefName="main")["reason"], "check_pr")
        self.assertEqual(self.status(headRefOid=self.base)["reason"], "stale_head")
        self.assertEqual(self.status(verified=self.base)["reason"], "stale_head")
        self.base = "b" * 40
        self.assertEqual(self.status()["reason"], "history_missing")

    def ready(self):
        """最新の develop を取り込み済みで、検証も済んだ状態にする。"""
        self.prepare(same_line=False)
        self.sync()
        self.git("commit", "-q", "-m", "merge")
        self.head = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(self.status()["status"], "waiting_merge")

    def test_a_verified_base_must_match_even_when_history_is_complete(self):
        self.ready()
        result = self.status(base="b" * 40)
        self.assertEqual(
            (result["status"], result["reason"]), ("blocked", "stale_base")
        )

    def test_merge_requires_confirmed_protection(self):
        self.ready()
        checks = RULES[1]["parameters"]
        for rules, missing in [
            (None, ["pull_request", "required_checks", "up_to_date"]),
            ([], ["pull_request", "required_checks", "up_to_date"]),
            (RULES[:1], ["required_checks", "up_to_date"]),
            (RULES[1:], ["pull_request"]),
            (
                [
                    RULES[0],
                    {
                        "type": "required_status_checks",
                        "parameters": {
                            **checks,
                            "strict_required_status_checks_policy": False,
                        },
                    },
                ],
                ["up_to_date"],
            ),
        ]:
            with self.subTest(missing=missing):
                result = self.status(rules=rules)
                self.assertEqual(result["reason"], "protection_unverified")
                self.assertEqual(result["missing"], missing)

    def test_classic_protection_is_accepted_only_when_strict_is_visible(self):
        self.ready()
        visible = {
            "requiredStatusCheckContexts": ["test"],
            "requiredApprovingReviewCount": 0,
        }
        rule = {
            "requiredStatusCheckContexts": ["test"],
            "requiresApprovingReviews": True,
            "requiresStrictStatusChecks": True,
        }
        for ref, reason in [
            ({"branchProtectionRule": rule, "refUpdateRule": visible}, None),
            (
                {"branchProtectionRule": None, "refUpdateRule": visible},
                "protection_unverified",
            ),
            (None, "protection_unverified"),
        ]:
            result = self.status(rules=[], merge={"ref": ref})
            self.assertEqual(result.get("reason"), reason)

    def test_required_checks_must_have_actually_succeeded(self):
        self.ready()

        def reason(*contexts, **changes):
            pull = {
                "headRefOid": self.head,
                "reviewThreads": connection(),
                "commits": commits(*contexts, **changes),
            }
            return self.status(merge={"pullRequest": pull}).get("reason")

        success = {"name": "test", "conclusion": "SUCCESS"}
        skipped = {"name": "test", "conclusion": "SKIPPED"}
        self.assertIsNone(reason(skipped, success))
        self.assertIsNone(reason({"context": "test", "state": "SUCCESS"}))
        self.assertEqual(reason(), "required_checks")
        self.assertEqual(reason(skipped), "required_checks")
        self.assertEqual(
            reason({"name": "other", "conclusion": "SUCCESS"}), "required_checks"
        )
        self.assertEqual(
            reason({"name": "test", "conclusion": None}), "required_checks"
        )
        self.assertEqual(reason(success, totalCount=101), "incomplete")

    def test_open_discussions_and_late_changes_stop_the_merge(self):
        self.ready()
        pull = {
            "headRefOid": self.head,
            "commits": commits({"name": "test", "conclusion": "SUCCESS"}),
        }
        for change, reason in [
            (
                {"reviewThreads": connection({"isResolved": False})},
                "unresolved_threads",
            ),
            (
                {"reviewThreads": {"totalCount": 101, "nodes": []}},
                "incomplete",
            ),
            ({"headRefOid": "c" * 40, "reviewThreads": connection()}, "stale_head"),
        ]:
            result = self.status(merge={"pullRequest": {**pull, **change}})
            self.assertEqual((result["status"], result["reason"]), ("blocked", reason))
        moved = {"defaultBranchRef": {"name": "develop", "target": {"oid": "c" * 40}}}
        self.assertEqual(self.status(merge=moved)["reason"], "stale_base")

    def test_abort_safely_preserves_both_commits(self):
        self.prepare()
        self.assertEqual(self.sync().returncode, 1)
        self.git("merge", "--abort")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.head)
        self.assertEqual((self.project / "feature").read_text(), "second\n")
        self.assertEqual(self.file.read_text(), "first\n")
        self.assertEqual(self.git("rev-parse", "develop").strip(), self.base)

    def test_release_and_branch_tools_reach_worker(self):
        self.prepare()
        self.check("HEAD")
        result = self.run_command(".harness/scripts/knowledge", "リリース PR")
        self.assertIn(".agents/skills/release/SKILL.md", result.stdout)
        policy = self.project / ".claude/skills/release/agents/openai.yaml"
        self.assertIn("allow_implicit_invocation: false", policy.read_text())
        self.assertIn(
            "--check-merge",
            self.run_command(".harness/scripts/status", "--help").stdout,
        )
        self.run_command(".harness/scripts/sync-branch", "--help")
