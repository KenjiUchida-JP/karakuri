"""担当権の排他、解放、復旧を、状態を持つ模擬 GitHub で確認する。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_github_state import ROOT, connection, data, issue, pr

# ref の作成は GitHub と同じく、同名があれば失敗する不可分な操作として模す。
GH = r"""
import hashlib, json, os, re, sys
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
request = " ".join(args)
fields = dict(a.split("=", 1) for a in args if "=" in a)
with (root / "calls").open("a") as file:
    file.write(request.replace("\n", " ") + "\n")

def fault(name):
    path = root / name
    if not path.exists():
        return False
    print(path.read_text(), file=sys.stderr)
    return True

def ref():
    path = root / "ref"
    return path.read_text() if path.exists() else None

if "graphql" in args:
    if fault("fail-read"):
        sys.exit(1)
    body = json.loads((root / "issue").read_text())
    repo = body["data"]["repository"]
    if "ref(qualifiedName" in request:
        oid = ref()
        date = "2026-01-02T03:04:05Z"
        repo["ref"] = oid and {"target": {"oid": oid, "committedDate": date}}
    print(json.dumps(body))
elif request.startswith("api -X POST") and "git/trees" in request:
    print(json.dumps({"sha": "e" * 40}))
elif request.startswith("api -X POST") and "git/commits" in request:
    print(json.dumps({"sha": hashlib.sha1(fields["message"].encode()).hexdigest()}))
elif request.startswith("api -X POST") and "git/refs" in request:
    if fault("fail-create"):
        sys.exit(1)
    # 内容を書き終えたファイルに名前を付け、途中の状態を見せない。
    part = root / f"part-{os.getpid()}"
    part.write_text(fields["sha"])
    try:
        os.link(part, root / "ref")
    except FileExistsError:
        sys.exit("gh: Reference already exists (HTTP 422)")
    if fault("fail-after-create"):
        sys.exit(1)
    print("{}")
elif request.startswith("api -X DELETE"):
    if fault("fail-delete"):
        sys.exit(1)
    (root / "ref").unlink()
    if fault("fail-after-delete"):
        sys.exit(1)
else:
    sys.exit("unexpected")
"""


class TestClaim(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        gh = self.folder / "gh"
        gh.write_text(f"#!{sys.executable}\n" + GH)
        gh.chmod(0o700)
        self.publish(issue())

    def publish(self, item):
        (self.folder / "issue").write_text(json.dumps(data(issue=item)))

    def fault(self, name, message="gh: Bad Gateway PRIVATE (HTTP 502)"):
        (self.folder / name).write_text(message)

    def ref(self):
        path = self.folder / "ref"
        return path.read_text() if path.exists() else None

    def invoke(self, *args):
        path = str(self.folder) + os.pathsep + os.environ["PATH"]
        return subprocess.run(
            [ROOT / "core/scripts/claim", *args],
            cwd=self.folder,
            env={**os.environ, "PATH": path},
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def claim(self, *args, code=0):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_only_one_of_simultaneous_coordinators_wins(self):
        for _ in range(5):
            with ThreadPoolExecutor(6) as pool:
                results = list(pool.map(lambda _: self.invoke("take", "42"), range(6)))
            winners = [r for r in results if r.returncode == 0]
            self.assertEqual(len(winners), 1, [r.stderr for r in results])
            won = json.loads(winners[0].stdout)
            self.assertEqual(won["claim"], self.ref())
            for result in results:
                if result is not winners[0]:
                    self.assertEqual(json.loads(result.stdout), {"status": "held"})
            self.claim("release", "42", won["claim"])

    def test_take_release_and_take_again(self):
        first = self.claim("take", "42")
        self.assertEqual(
            (first["status"], first["issue"]["status"]), ("taken", "ready")
        )
        self.assertEqual(
            self.claim("release", "42", first["claim"])["status"], "released"
        )
        self.assertIsNone(self.ref())
        second = self.claim("take", "42")
        self.assertNotEqual(first["claim"], second["claim"])
        # 前回の担当権では、後から取得した担当を解放できない。
        self.assertEqual(
            self.claim("release", "42", first["claim"], code=1), {"status": "held"}
        )
        self.assertEqual(self.ref(), second["claim"])

    def test_winner_sees_work_finished_by_the_previous_holder(self):
        merged = pr(state="MERGED")
        self.publish(issue(state="CLOSED", prs=connection(merged)))
        self.assertEqual(self.claim("take", "42")["issue"]["status"], "merged")
        self.claim("release", "42", self.ref())
        moved = issue(milestone={"number": 10, "state": "OPEN"})
        self.publish(moved)
        taken = self.claim("take", "42", "--milestone-number", "9")
        self.assertEqual(taken["issue"]["reason"], "milestone_changed")

    def test_abandoned_claim_is_shown_and_never_taken_over(self):
        self.assertEqual(self.claim("show", "42"), {"status": "free"})
        taken = self.claim("take", "42")
        self.assertEqual(self.claim("take", "42", code=1), {"status": "held"})
        shown = self.claim("show", "42")
        self.assertEqual(
            shown,
            {
                "status": "held",
                "claim": taken["claim"],
                "since": "2026-01-02T03:04:05Z",
            },
        )
        self.claim("release", "42", shown["claim"])
        self.assertEqual(self.claim("take", "42")["status"], "taken")

    def test_lost_response_after_creation_is_still_ours(self):
        self.fault("fail-after-create")
        self.assertEqual(self.claim("take", "42")["claim"], self.ref())

    def test_failed_creation_is_not_a_claim(self):
        for message, kind in [
            ("gh: Resource not accessible PRIVATE (HTTP 403)", "permission"),
            ("gh: Repository rule violations PRIVATE (HTTP 422)", "unknown"),
        ]:
            self.fault("fail-create", message)
            result = self.claim("take", "42", code=1)
            self.assertEqual((result["status"], result["problem"]), ("unknown", kind))
            self.assertRegex(result["claim"], "^[0-9a-f]{40}$")
            self.assertIsNone(self.ref())
            # 結果が不明でも、控えた ID で後から安全に片付けられる。
            self.assertEqual(
                self.claim("release", "42", result["claim"])["status"], "released"
            )

    def test_unreadable_state_never_writes(self):
        self.fault("fail-read", "gh: PRIVATE (HTTP 401)")
        for args in (("take", "42"), ("release", "42", "a" * 40), ("show", "42")):
            result = self.invoke(*args)
            self.assertEqual((result.returncode, result.stdout), (1, ""))
            self.assertIn("[auth]", result.stderr)
        self.assertNotIn("-X", (self.folder / "calls").read_text())

    def test_release_confirms_an_uncertain_deletion(self):
        taken = self.claim("take", "42")
        self.fault("fail-delete")
        result = self.invoke("release", "42", taken["claim"])
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("[network]", result.stderr)
        self.assertEqual(self.ref(), taken["claim"])
        (self.folder / "fail-delete").unlink()
        self.fault("fail-after-delete")
        self.assertEqual(
            self.claim("release", "42", taken["claim"])["status"], "released"
        )

    def test_claim_branch_carries_no_project_files(self):
        self.claim("take", "42")
        calls = (self.folder / "calls").read_text()
        # 元の内容を引き継がず、push で動くワークフローを含めない。
        self.assertNotIn("base_tree", calls)
        self.assertNotIn("parents", calls)
        self.assertIn("ref=refs/heads/harness-claim/issue-42", calls)
        self.assertNotIn("force", calls)

    def test_invalid_arguments_do_not_contact_github(self):
        for args in (("take", "0"), ("release", "42"), ("release", "42", "main"), ()):
            self.assertEqual(self.invoke(*args).returncode, 2)
        self.assertFalse((self.folder / "calls").exists())


if __name__ == "__main__":
    unittest.main()
