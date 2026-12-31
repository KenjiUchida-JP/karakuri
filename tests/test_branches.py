"""一時リポジトリで導入後の追従、競合、マージ直前の判定を確認する。"""

import json

from test_github_state import connection, issue, pr
from test_setup import InstalledProject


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
        gh.write_text('#!/bin/sh\ncat "$(dirname "$0")/response"\n')
        gh.chmod(0o700)

    def status(self, default="develop", branch="issue-42", verified=None, **changes):
        request = pr(baseRefName=default, headRefName=branch)
        request["headRefOid"] = self.head
        request["commits"]["nodes"][0]["commit"]["oid"] = self.head
        request.update(changes)
        repo = {
            "nameWithOwner": "test/project",
            "defaultBranchRef": {"name": default, "target": {"oid": self.base}},
            "issue": issue(prs=connection(request)),
        }
        (self.bin / "response").write_text(json.dumps({"data": {"repository": repo}}))
        response = self.run_command(
            ".harness/scripts/status", "42", "--check-merge", verified or self.head
        )
        return json.loads(response.stdout)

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
