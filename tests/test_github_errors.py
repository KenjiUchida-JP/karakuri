"""GitHub の失敗の分類と診断を、実際の gh のエラー文を模した応答で確認する。"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.scripts import github_state

ROOT = Path(__file__).resolve().parents[1]

# gh 2.108.0 の出力。種類、終了コード、標準エラー、標準出力の errors。
FAILURES = [
    ("auth", 1, "gh: Bad credentials (HTTP 401)", None),
    ("auth", 4, "To get started with GitHub CLI, please run:  gh auth login", None),
    (
        "repository",
        1,
        (
            'error parsing "owner" value: none of the git remotes configured for this '
            "repository point to a known GitHub host. To tell gh about a new GitHub "
            "host, please use `gh auth login`"
        ),
        None,
    ),
    (
        "repository",
        1,
        'error parsing "owner" value: failed to run git: fatal: not a git repository',
        None,
    ),
    (
        "network",
        1,
        (
            'Post "https://api.github.com/graphql": dial tcp: lookup api.github.com: '
            "no such host"
        ),
        None,
    ),
    ("network", 1, "gh: Bad Gateway (HTTP 502)", None),
    ("permission", 1, "gh: Must have admin rights to Repository. (HTTP 403)", None),
    (
        "permission",
        1,
        "gh: Resource not accessible by personal access token",
        {"type": "FORBIDDEN"},
    ),
    ("rate_limit", 1, "gh: API rate limit exceeded for user ID 1. (HTTP 403)", None),
    ("rate_limit", 1, "gh: slow down", {"type": "RATE_LIMITED"}),
    ("rate_limit", 1, "gh: Forbidden (HTTP 403)", {"type": "RATE_LIMITED"}),
    ("rate_limit", 1, "HTTP 403", {"extensions": {"code": "RATE_LIMIT"}}),
    (
        "not_found",
        1,
        "gh: Could not resolve to a Repository with the name 'a/b'.",
        {"type": "NOT_FOUND"},
    ),
    ("not_found", 1, "gh: Not Found (HTTP 404)", None),
    (
        "api_mismatch",
        1,
        "gh: Field 'nope' doesn't exist on type 'Repository'",
        {"extensions": {"code": "undefinedField"}},
    ),
    ("unknown", 1, "PRIVATE", None),
]


def response(code, stderr, error):
    body = json.dumps({"data": None, "errors": [error]}) if error else ""
    return subprocess.CompletedProcess([], code, body.encode(), stderr.encode())


class TestFailures(unittest.TestCase):
    def query_failure(self, *results):
        with (
            mock.patch.object(
                github_state.subprocess, "run", side_effect=results
            ) as run,
            mock.patch.object(github_state.time, "sleep") as sleep,
        ):
            with self.assertRaises(github_state.GitHubError) as caught:
                github_state.query("viewerPermission")
            return caught.exception.kind, run.call_count, sleep.call_count

    def test_real_messages_are_classified_and_only_network_is_retried(self):
        for kind, code, stderr, error in FAILURES:
            with self.subTest(kind=kind, stderr=stderr):
                attempts = 3 if kind == "network" else 1
                results = [response(code, stderr, error)] * attempts
                self.assertEqual(
                    self.query_failure(*results), (kind, attempts, attempts - 1)
                )

    def test_failures_without_a_response(self):
        for error, kind in [
            (FileNotFoundError(), "gh_missing"),
            (PermissionError(), "denied"),
            (subprocess.TimeoutExpired("gh", 60), "network"),
        ]:
            with self.subTest(kind=kind):
                self.assertEqual(self.query_failure(error), (kind, 1, 0))
        # 終了コードが成功でも、エラーや不正な応答を成功とみなさない。
        self.assertEqual(
            self.query_failure(response(0, "", {"type": "FORBIDDEN"}))[0], "permission"
        )
        self.assertEqual(self.query_failure(response(0, "", None))[0], "api_mismatch")

    def test_a_temporary_network_failure_recovers(self):
        success = subprocess.CompletedProcess(
            [], 0, b'{"data": {"repository": {"viewerPermission": "READ"}}}', b""
        )
        offline = response(1, "dial tcp: connection refused", None)
        with (
            mock.patch.object(
                github_state.subprocess, "run", side_effect=[offline, success]
            ),
            mock.patch.object(github_state.time, "sleep"),
        ):
            self.assertEqual(
                github_state.query("viewerPermission"), {"viewerPermission": "READ"}
            )

    def test_every_kind_has_an_action(self):
        self.assertLessEqual({kind for kind, *_ in FAILURES}, set(github_state.ACTIONS))


class TestCommands(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.project = self.folder / "project"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", self.project], check=True)
        self.origin("git@github.com:Test/Project.git")

    def origin(self, url):
        subprocess.run(
            ["git", "-C", self.project, "config", "remote.origin.url", url], check=True
        )

    def gh(self, script):
        path = self.folder / "gh"
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o700)

    def invoke(self, command, *args):
        return subprocess.run(
            [ROOT / "core/scripts" / command, *args],
            cwd=self.project,
            env={
                **os.environ,
                "PATH": str(self.folder) + os.pathsep + os.environ["PATH"],
            },
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def repository(self, **changes):
        empty = {"nodes": [], "totalCount": 0}
        body = {
            "nameWithOwner": "test/project",
            "defaultBranchRef": {"name": "main"},
            "viewerPermission": "WRITE",
            "hasIssuesEnabled": True,
            "isArchived": False,
            "issues": empty,
            "pullRequests": empty,
            "milestones": empty,
            **changes,
        }
        (self.folder / "body").write_text(json.dumps({"data": {"repository": body}}))
        self.gh('cat "$(dirname "$0")/body"\n')

    def diagnose(self, problem=None):
        result = self.invoke("doctor")
        self.assertEqual(result.returncode, 1 if problem else 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report.get("problem"), problem)
        self.assertEqual("action" in report, bool(problem))
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        return report

    def test_scripts_report_the_kind_without_the_original_message(self):
        self.gh('echo "gh: Bad credentials PRIVATE (HTTP 401)" >&2; exit 1\n')
        for command, args in [("status", ["1"]), ("next", ["--issue", "1"])]:
            result = self.invoke(command, *args)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("[auth]", result.stderr)
            self.assertNotIn("PRIVATE", result.stderr)

    def test_healthy_environment_does_not_promise_write_access(self):
        self.repository()
        self.assertEqual(
            self.diagnose(),
            {
                "git": "ok",
                "gh": "ok",
                "network": "ok",
                "authentication": "ok",
                "repository": "ok",
                "graphql": "ok",
                "issues": "readable",
                "pull_requests": "readable",
                "milestones": "readable",
                "viewer_permission": "WRITE",
                "write_permission": "unverified",
            },
        )

    def test_repository_problems(self):
        self.repository(viewerPermission="READ")
        self.assertEqual(
            self.diagnose("permission")["write_permission"], "insufficient"
        )
        self.repository(isArchived=True)
        self.assertEqual(
            self.diagnose("permission")["write_permission"], "insufficient"
        )
        self.repository(hasIssuesEnabled=False)
        self.assertEqual(self.diagnose("issues_disabled")["issues"], "disabled")
        self.repository(nameWithOwner="other/project")
        self.assertEqual(self.diagnose("repository")["repository"], "mismatch")
        self.repository()
        for url in (
            "https://github.com/test/project",
            "ssh://git@github.com/test/project.git/",
        ):
            self.origin(url)
            self.diagnose()

    def test_first_failure_is_separated_from_unverified_items(self):
        for script, problem, failed, confirmed in [
            ('echo "PRIVATE (HTTP 401)" >&2; exit 1', "auth", "authentication", "gh"),
            ('echo "gh auth login" >&2; exit 4', "auth", "authentication", "gh"),
            ('echo "x (HTTP 404)" >&2; exit 1', "not_found", "repository", "network"),
        ]:
            with self.subTest(problem=problem):
                self.gh(script + "\n")
                report = self.diagnose(problem)
                self.assertEqual(report[failed], "failed")
                self.assertEqual(report[confirmed], "ok")
                self.assertEqual(report["issues"], "unverified")
                self.assertEqual(report["write_permission"], "unverified")

    def test_only_the_unreadable_item_is_reported(self):
        self.repository()
        self.gh(
            'case "$*" in *"pullRequests("*) echo "x (HTTP 403)" >&2; exit 1;; esac\n'
            'cat "$(dirname "$0")/body"\n'
        )
        report = self.diagnose("permission")
        self.assertEqual(report["issues"], "readable")
        self.assertEqual(report["pull_requests"], "failed")
        self.assertEqual(report["milestones"], "readable")

    def test_rate_limit_stops_probes_and_only_checks_reset_time(self):
        self.repository()
        self.gh(
            'dir=$(dirname "$0")\n'
            'echo "$2" >> "$dir/calls"\n'
            'case "$*" in\n'
            '    *"issues("*) echo "HTTP 429" >&2; exit 1 ;;\n'
            '    *"rate_limit"*) echo \'{"resources":{"graphql":{"remaining":0,"reset":1893456000}}}\'; exit ;;\n'
            "esac\n"
            'cat "$dir/body"\n'
        )
        report = self.diagnose("rate_limit")
        self.assertEqual(report["issues"], "failed")
        self.assertEqual(report["pull_requests"], "unverified")
        self.assertEqual(report["milestones"], "unverified")
        self.assertEqual(report["retry_after"], "2030-01-01T00:00:00Z")
        self.assertEqual(
            (self.folder / "calls").read_text().splitlines(),
            ["graphql", "graphql", "rate_limit"],
        )

    def test_rate_limit_shows_when_to_resume(self):
        for remaining, expected in [(0, "2030-01-01T00:00:00Z"), (10, None)]:
            self.gh(
                'if [ "$2" = rate_limit ]; then\n'
                f'echo \'{{"resources":{{"graphql":{{"remaining":{remaining},"reset":1893456000}}}}}}\'\n'
                'else echo "API rate limit exceeded (HTTP 403)" >&2; exit 1; fi\n'
            )
            self.assertEqual(self.diagnose("rate_limit")["retry_after"], expected)


if __name__ == "__main__":
    unittest.main()
