"""配布物とプロジェクトの境界を、実際のインストーラーで検証する。"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 指定した回数の書き込み後に、例外または強制終了を起こす。
INTERRUPT = """
import os, sys
source, limit, how = sys.argv[1], int(sys.argv[2]), sys.argv[3]
sys.argv = ["install.py", *sys.argv[4:]]
sys.path.insert(0, source)
import install
original = install.write
count = 0
def write(*args):
    global count
    if count == limit:
        if how == "kill":
            os._exit(9)
        raise OSError("disk full")
    count += 1
    original(*args)
install.write = write
install.main()
"""


def broken_links(root, page):
    """文書内の相対リンクのうち、ファイルまたは見出しがないものを返す。"""

    def anchors(path):
        for title in re.findall(r"^#+ (.+)$", path.read_text(), re.MULTILINE):
            title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).lower()
            yield re.sub(r"[^\w\- ]", "", title).replace(" ", "-")

    source = root / page
    for link in re.findall(r"\]\(([^)\s]+)\)", source.read_text()):
        if re.match(r"[a-z]+:", link):
            continue
        name, _, anchor = link.partition("#")
        target = source.parent / name if name else source
        if not target.exists() or (anchor and anchor not in anchors(target)):
            yield link


class TestInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "project A"
        self.project.mkdir()
        self.source = ROOT

    def install(self, *args, success=True):
        result = subprocess.run(
            ["sh", self.source / "install.sh", *args],
            cwd=self.project,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def write(self, name, text):
        path = self.project / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text)
        return path

    def snapshot(self):
        return {
            str(p.relative_to(self.project)): os.readlink(p)
            if p.is_symlink()
            else p.read_bytes()
            for p in self.project.rglob("*")
            if p.is_symlink() or p.is_file()
        }

    def interrupt(self, limit, how, *args):
        return subprocess.run(
            [sys.executable, "-B", "-c", INTERRUPT, str(self.source), str(limit), how]
            + list(args),
            cwd=self.project,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

    def state(self):
        """内容に加えて、空のディレクトリと権限も比較する。"""
        return self.snapshot(), {
            str(p.relative_to(self.project)): p.lstat().st_mode
            for p in self.project.rglob("*")
        }

    def new_version(self):
        self.source = self.project.parent / "distribution"
        self.source.mkdir()
        for name in ("core", "skills", "templates"):
            shutil.copytree(ROOT / name, self.source / name)
        for name in ("install.sh", "install.py"):
            shutil.copy(ROOT / name, self.source)
        (self.source / "VERSION").write_text("99.0.0\n")

    def test_preview_install_and_repeat(self):
        self.assertIn(".harness/scripts/route", self.install("--dry-run"))
        self.assertFalse(list(self.project.iterdir()))
        self.install()
        root = self.project
        for name in ("build", "breakdown", "kickoff", "release", "verify"):
            link = root / ".claude/skills" / name
            self.assertTrue(link.is_symlink())
            self.assertFalse(os.path.isabs(os.readlink(link)))
            self.assertEqual(link.resolve(), root / ".agents/skills" / name)
            self.assertTrue((link / "SKILL.md").is_file())
        for name in ("worker", "planner"):
            body = f".harness/agents/{name}.md"
            self.assertTrue((root / body).is_file())
            for tool, ext in [("claude", "md"), ("codex", "toml"), ("grok", "md")]:
                config = root / f".{tool}/agents/{name}.{ext}"
                self.assertIn(body, config.read_text())
        self.assertTrue((root / ".github/pull_request_template.md").is_file())
        self.assertIn("/.reports/", (root / ".gitignore").read_text())
        self.assertEqual(
            (root / ".harness/VERSION").read_text(), (ROOT / "VERSION").read_text()
        )
        self.assertFalse((root / "scripts").exists())
        self.assertFalse((root / "tests").exists())
        before = self.snapshot()
        self.install()
        self.install("--update")
        self.assertEqual(before, self.snapshot())

    def test_existing_project_keeps_content_and_learned_skills(self):
        for name in ("AGENTS.md", "CLAUDE.md", ".gitignore"):
            self.write(name, "USER\n")
        files = [
            "README.md",
            "REVIEW.md",
            "docs/PRODUCT.md",
            "scripts/next",
            "src/main.py",
            ".agents/skills/custom/SKILL.md",
            ".claude/settings.json",
            ".github/pull_request_template.md",
            ".github/workflows/test.yml",
            "knowledge/docker.md",
            ".agents/skills/verify/SKILL.md",
        ]
        for name in files:
            self.write(name, "PROJECT")
        self.install()
        self.assertTrue((self.project / ".claude/skills/custom").is_symlink())
        self.install("--update")
        for name in files:
            self.assertEqual((self.project / name).read_text(), "PROJECT")
        for name in ("AGENTS.md", "CLAUDE.md", ".gitignore"):
            content = (self.project / name).read_text()
            self.assertTrue(content.startswith("USER\n"))
            self.assertEqual(content.count("harness:begin"), 1)

    def test_update_managed_block_and_keep_local_changes(self):
        self.install()
        self.new_version()
        (self.source / "core/scripts/status").write_text("v2")
        (self.source / "templates/AGENTS.md").write_text("New common rules\n")
        agents = self.project / "AGENTS.md"
        agents.write_text(agents.read_text() + "LOCAL\n")
        model = self.write(".harness/models/codex.json", "custom")
        verify = self.write(".agents/skills/verify/SKILL.md", "custom")
        (self.project / "docs/DESIGN.md").unlink()
        before = self.snapshot()
        self.assertIn(".harness/scripts/status", self.install("--update", "--dry-run"))
        self.assertEqual(before, self.snapshot())
        self.install("--update")
        self.assertEqual((self.project / ".harness/scripts/status").read_text(), "v2")
        self.assertIn("New common rules", agents.read_text())
        self.assertTrue(agents.read_text().endswith("LOCAL\n"))
        self.assertEqual(verify.read_text(), "custom")
        self.assertEqual(model.read_text(), "custom")
        self.assertFalse((self.project / "docs/DESIGN.md").exists())

    def test_conflicts_abort_before_writing_anything(self):
        self.install()
        self.new_version()
        path = ".harness/models/codex.json"
        self.write(path, "PRIVATE")
        (self.source / "core/models/codex.json").write_text("NEW")
        before = self.snapshot()
        for opts in [("--update",), ("--update", "--dry-run")]:
            log = self.install(*opts, success=False)
            self.assertIn(path, log)
            self.assertNotIn("PRIVATE", log)
            self.assertEqual(before, self.snapshot())

    def test_does_not_take_over_existing_skill_or_follow_symlinks(self):
        self.install("--update", success=False)
        skill = self.write(".agents/skills/build/SKILL.md", "CUSTOM")
        before = self.snapshot()
        self.assertIn("build", self.install(success=False))
        self.assertEqual(before, self.snapshot())
        skill.unlink()
        outside = self.project.parent / "outside"
        outside.mkdir()
        (self.project / ".harness").symlink_to(outside)
        self.install(success=False)
        self.assertFalse(list(outside.iterdir()))
        self.assertFalse((self.project / "AGENTS.md").exists())

    def test_installed_scripts_and_new_skill_link(self):
        self.install()
        self.write("knowledge/example.md", "## HTTP 404\n原因\n")
        self.write(".agents/skills/http-check/SKILL.md", "HTTP 404")
        scripts = self.project / ".harness/scripts"

        def run(command, *args):
            return subprocess.run(
                [scripts / command, *args],
                cwd=self.project,
                text=True,
                check=True,
                capture_output=True,
                timeout=15,
            ).stdout

        self.assertEqual(json.loads(run("route", "codex", "標準"))["status"], "assign")
        subprocess.run(["git", "init", "-q", self.project], check=True)
        found = json.loads(run("knowledge", "HTTP 404"))
        self.assertEqual((len(found["skills"]), len(found["tips"])), (1, 1))
        link = self.project / ".claude/skills/http-check"
        run("sync-skills", "--dry-run")
        self.assertFalse(link.exists())
        run("sync-skills")
        self.assertEqual((link / "SKILL.md").read_text(), "HTTP 404")
        run("sync-skills")

    def test_unrelated_claude_skill_and_broken_block_are_not_overwritten(self):
        custom = self.write(".claude/skills/build/SKILL.md", "mine")
        before = self.snapshot()
        self.assertIn(".claude/skills/build", self.install(success=False))
        self.assertEqual(self.snapshot(), before)
        custom.parent.rename(custom.parent.with_name("custom"))
        self.write("AGENTS.md", "User\n<!-- harness:begin -->\n")
        before = self.snapshot()
        self.assertIn("AGENTS.md", self.install(success=False))
        self.assertEqual(self.snapshot(), before)

    def test_installer_refuses_unrelated_harness_and_missing_distribution_files(self):
        self.write(".harness/foreign", "existing installation")
        before = self.snapshot()
        self.assertIn(".harness", self.install(success=False))
        self.assertEqual(self.snapshot(), before)
        (self.project / ".harness").rename(self.project / "prior")
        self.new_version()
        (self.source / "core/scripts/status").unlink()
        before = self.snapshot()
        self.install(success=False)
        self.assertEqual(self.snapshot(), before)

    def test_no_implicit_upgrade_or_downgrade(self):
        self.install()
        self.new_version()
        before = self.snapshot()
        self.install(success=False)
        self.assertEqual(before, self.snapshot())
        self.install("--update")
        self.source = ROOT
        before = self.snapshot()
        self.install("--update", success=False)
        self.assertEqual(before, self.snapshot())

    def test_explicit_target_and_executable_permissions_in_archive(self):
        self.new_version()
        (self.source / "core/scripts/status").chmod(0o644)
        target = self.project / "new project"
        self.install("--target", target, "--dry-run")
        self.assertFalse(target.exists())
        self.install("--target", target)
        self.assertTrue(os.access(target / ".harness/scripts/status", os.X_OK))
        self.assertFalse((self.project / ".harness").exists())

    def test_failed_update_is_rolled_back_and_killed_update_recovers(self):
        self.install()
        self.new_version()
        (self.source / "core/scripts/status").write_text("v2")
        (self.source / "core/scripts/next").write_text("v2")
        (self.source / "core/agents/worker.md").write_text("v2")
        (self.source / "templates/AGENTS.md").write_text("v2")
        before = self.state()
        pristine = self.project.with_name("pristine")
        shutil.copytree(self.project, pristine, symlinks=True)
        self.install("--update")
        expected = self.state()
        for how in ("error", "kill"):
            for limit in range(20):
                with self.subTest(how=how, limit=limit):
                    shutil.rmtree(self.project)
                    shutil.copytree(pristine, self.project, symlinks=True)
                    result = self.interrupt(limit, how, "--update")
                    if result.returncode == 0:
                        self.assertEqual(self.state(), expected)
                        break
                    if how == "error":
                        self.assertIn("disk full", result.stderr)
                        self.assertEqual(self.state(), before)
                    else:
                        interrupted = self.state()
                        self.install("--update", "--dry-run")
                        self.assertEqual(self.state(), interrupted)
                    self.install("--update")
                    self.assertEqual(self.state(), expected)
            else:
                self.fail("更新が完了しない")
            self.assertGreater(limit, 5)

    def test_interrupted_first_install_can_be_repeated(self):
        self.write("AGENTS.md", "USER\n")
        before = self.state()
        self.assertNotEqual(self.interrupt(20, "error").returncode, 0)
        self.assertEqual(self.state(), before)
        for limit in (0, 1, 2, 20):
            self.interrupt(limit, "kill")
            self.install()
            self.assertFalse((self.project / ".harness/.update").exists())
            self.assertTrue((self.project / "AGENTS.md").read_text().startswith("USER"))
            shutil.rmtree(self.project)
            self.project.mkdir()
            self.write("AGENTS.md", "USER\n")

    def test_recovery_never_discards_edits_made_after_the_interruption(self):
        self.install()
        self.new_version()
        (self.source / "core/agents/worker.md").write_text("v2")
        self.assertEqual(self.interrupt(3, "kill", "--update").returncode, 9)
        self.write(".harness/agents/worker.md", "PRIVATE")
        interrupted = self.state()
        log = self.install("--update", success=False)
        self.assertIn(".harness/agents/worker.md", log)
        self.assertNotIn("PRIVATE", log)
        self.assertEqual(self.state(), interrupted)

    def test_reinstall_restores_lost_executable_permission(self):
        self.install()
        scripts = self.project / ".harness/scripts"
        custom = self.write(".harness/scripts/next", "custom")
        for args in ((), ("--update",)):
            (scripts / "status").chmod(0o644)
            custom.chmod(0o644)
            self.install("--dry-run", *args)
            self.assertFalse(os.access(scripts / "status", os.X_OK))
            self.assertIn(".harness/scripts/status", self.install(*args))
            self.assertTrue(os.access(scripts / "status", os.X_OK))
            self.assertTrue(os.access(custom, os.X_OK))
            self.assertEqual(custom.read_text(), "custom")
            self.assertIn("変更なし", self.install(*args))

    def test_links_in_documents_resolve_in_source_and_installed_project(self):
        self.install()
        for root, pages in [
            (
                ROOT,
                (
                    "README.md",
                    "AGENTS.md",
                    "CLAUDE.md",
                    "core/GUIDE.md",
                    "core/environment.md",
                    "core/writing.md",
                    "core/verify.md",
                ),
            ),
            (
                self.project,
                (
                    "README.md",
                    "AGENTS.md",
                    "CLAUDE.md",
                    ".harness/GUIDE.md",
                    ".harness/environment.md",
                    ".harness/writing.md",
                    ".harness/verify.md",
                    ".agents/skills/verify/SKILL.md",
                ),
            ),
        ]:
            for page in pages:
                with self.subTest(root=root, page=page):
                    self.assertEqual(list(broken_links(root, page)), [])

    def test_writing_guide_updates_without_replacing_editorial_policy(self):
        local = (
            "docs/PRODUCT.md",
            "docs/DESIGN.md",
            "REVIEW.md",
            ".agents/skills/edit-manual/SKILL.md",
            ".agents/skills/verify/SKILL.md",
        )
        for name in local:
            self.write(name, "独自の方針")
        self.install()
        guide = self.project / ".harness/writing.md"
        self.assertTrue(guide.is_file())
        for name in (
            "AGENTS.md",
            ".agents/skills/kickoff/SKILL.md",
            ".harness/agents/worker.md",
            ".harness/verify.md",
        ):
            self.assertIn("writing.md", (self.project / name).read_text(), name)
        self.new_version()
        (self.source / "core/writing.md").write_text("新版の共通手順")
        self.install("--update")
        self.assertEqual(guide.read_text(), "新版の共通手順")
        for name in local:
            self.assertEqual((self.project / name).read_text(), "独自の方針", name)

    def test_environment_updates_keep_user_ci_and_project_checks(self):
        ci = self.write(".github/workflows/security.yml", "custom CI")
        verify = self.write(".agents/skills/verify/SKILL.md", "custom checks")
        self.install()
        self.new_version()
        managed = (
            "environment.md",
            "scripts/runtime",
            "scripts/security",
            "examples/security.yml",
        )
        for name in managed:
            (self.source / "core" / name).write_text("updated")
        self.install("--update")
        for name in managed:
            self.assertEqual((self.project / ".harness" / name).read_text(), "updated")
        self.assertEqual(ci.read_text(), "custom CI")
        self.assertEqual(verify.read_text(), "custom checks")

    def test_common_verification_reaches_projects_with_their_own_verify(self):
        self.write(".agents/skills/verify/SKILL.md", "PROJECT")
        self.install()
        self.assertIn(
            ".harness/verify.md",
            (self.project / ".harness/agents/worker.md").read_text(),
        )
        self.new_version()
        (self.source / "core/verify.md").write_text("v2")
        self.install("--update")
        self.assertEqual((self.project / ".harness/verify.md").read_text(), "v2")
        skill = self.project / ".agents/skills/verify/SKILL.md"
        self.assertEqual(skill.read_text(), "PROJECT")

    def test_unknown_backup_folder_is_never_removed(self):
        for prepare in (lambda: None, self.install):
            prepare()
            for name in ("notes.txt", "0", "owner", "folder/file"):
                with self.subTest(name=name, installed=prepare == self.install):
                    path = self.write(f".harness/.update/{name}", "PRIVATE")
                    before = self.state()
                    for args in ((), ("--dry-run",)):
                        log = self.install(*args, success=False)
                        self.assertIn(".harness/.update", log)
                        self.assertNotIn("PRIVATE", log)
                        self.assertEqual(self.state(), before)
                    shutil.rmtree(path.parents[len(Path(name).parts) - 1])

    def test_unknown_file_in_an_interrupted_backup_is_kept(self):
        self.install()
        self.new_version()
        (self.source / "core/agents/worker.md").write_text("v2")
        self.assertEqual(self.interrupt(2, "kill", "--update").returncode, 9)
        note = self.write(".harness/.update/notes.txt", "PRIVATE")
        before = self.state()
        self.assertIn(".harness/.update", self.install("--update", success=False))
        self.assertEqual(self.state(), before)
        note.unlink()
        self.install("--update")
        self.assertFalse(note.parent.exists())

    def test_backup_lookalikes_are_kept_before_and_after_journaling(self):
        self.install()
        self.new_version()
        for limit in (0, 2):
            (self.source / "VERSION").write_text(f"99.0.{limit}\n")
            self.assertEqual(self.interrupt(limit, "kill", "--update").returncode, 9)
            for name in ("new-notes", "new-12345678", "new-" + "a" * 32, "9999"):
                with self.subTest(limit=limit, name=name):
                    note = self.write(f".harness/.update/{name}", "PRIVATE")
                    try:
                        before = self.state()
                        for args in (("--dry-run",), ()):
                            log = self.install("--update", *args, success=False)
                            self.assertIn(".harness/.update", log)
                            self.assertEqual(self.state(), before)
                    finally:
                        note.unlink(missing_ok=True)
            # 実際の書きかけの一時ファイルは復旧時に片付けられる。
            backup = self.project / ".harness/.update"
            staging = (backup / "owner").read_text().splitlines()[1]
            (backup / staging).write_bytes(b"partial")
            self.install("--update")
            self.assertFalse(backup.exists())

    def test_recovery_record_cannot_touch_files_outside_the_distribution(self):
        self.install()
        self.new_version()
        (self.source / "core/agents/worker.md").write_text("v2")
        self.assertEqual(self.interrupt(2, "kill", "--update").returncode, 9)
        self.write("src/main.py", "PRIVATE")
        (self.project / "link").symlink_to("target")
        journal = self.project / ".harness/.update/journal.json"
        original = json.loads(journal.read_text())
        digest = hashlib.sha256(b"PRIVATE").hexdigest()
        entry = {"name": "src/main.py", "before": None, "after": digest}
        for change in (
            {"files": [entry]},
            {"files": [{**entry, "name": "../outside"}]},
            {"files": [{**entry, "name": ".agents/skills/verify/../x"}]},
            {"links": {"link": "target"}},
            {"links": {".claude/skills/build": "target"}},
            {"folders": ["src"]},
            {"files": None},
        ):
            with self.subTest(change=change):
                journal.write_text(json.dumps({**original, **change}))
                before = self.state()
                self.install("--update", success=False)
                self.assertEqual(self.state(), before)
        journal.write_text(json.dumps(original))
        self.install("--update")

    def test_concurrent_installation_is_refused_without_changes(self):
        for target in (self.project, self.project / "new/project"):
            target.mkdir(parents=True, exist_ok=True)
            folder = os.open(target, os.O_RDONLY)
            fcntl.flock(folder, fcntl.LOCK_EX)
            before = self.state()
            for args in ((), ("--dry-run",)):
                log = self.install("--target", target, *args, success=False)
                self.assertIn("実行中", log)
                self.assertEqual(self.state(), before)
            os.close(folder)
            self.install("--target", target)

    def test_failed_start_does_not_leave_a_new_target(self):
        before = self.state()
        self.install("--target", self.project / "a/b", "--update", success=False)
        self.assertEqual(self.state(), before)
