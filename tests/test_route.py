"""Worker の起動設定を実際の CLI で確認する。外部サービスは呼び出さない。"""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "core/scripts" / "route"


class TestRoute(unittest.TestCase):
    def invoke(self, *args, script=SCRIPT):
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.run(
                [script, *args],
                check=False,
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=15,
            )

    def route(self, *args):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_product_specific_profiles(self):
        for product in ("claude", "codex", "grok"):
            path = SCRIPT.parents[1] / "models" / f"{product}.json"
            profiles = json.loads(path.read_text(encoding="utf-8"))
            for level in ("軽い", "標準", "難しい"):
                with self.subTest(product=product, level=level):
                    self.assertEqual(
                        self.route(product, level),
                        {"status": "assign", "difficulty": level, **profiles[level]},
                    )

    def test_grok_can_pin_a_model_but_invalid_settings_stop_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "models").mkdir()
            (root / "scripts").mkdir()
            script = root / "scripts/route"
            shutil.copy(SCRIPT, script)
            shutil.copy(SCRIPT.with_name("github_state.py"), script.parent)
            path = root / "models/grok.json"
            profile = {"model": "test-model", "effort": "medium"}
            path.write_text(json.dumps({"標準": profile}))
            result = self.invoke("grok", "標準", script=script)
            self.assertEqual(json.loads(result.stdout)["model"], "test-model")
            for invalid in [
                {**profile, "select": "上位"},
                {**profile, "effort": "invalid"},
                {**profile, "model": "test\nPRIVATE"},
            ]:
                path.write_text(json.dumps({"標準": invalid}))
                result = self.invoke("grok", "標準", script=script)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertNotIn("PRIVATE", result.stderr)

    def test_only_one_step_for_an_approved_retry(self):
        for level, reason, target in [
            ("軽い", "stuck", "標準"),
            ("標準", "review", "難しい"),
        ]:
            result = self.route(
                "codex", level, "--escalate", reason, "--ceiling", "難しい"
            )
            self.assertEqual(result["difficulty"], target)
            self.assertEqual(result["status"], "promote")
            self.assertEqual(result["model"], self.route("codex", target)["model"])

    def test_no_implicit_upgrade_or_downgrade(self):
        for args in [
            ("軽い", "--escalate", "stuck"),
            ("標準", "--escalate", "review", "--ceiling", "標準"),
            ("難しい", "--escalate", "stuck", "--ceiling", "難しい"),
            ("難しい", "--ceiling", "標準"),
        ]:
            result = self.route("claude", *args)
            self.assertEqual(result["status"], "decision")
            self.assertNotIn("model", result)
            self.assertNotIn("effort", result)

    def test_invalid_input_cannot_choose_a_model(self):
        for args in [
            ("../claude", "標準"),
            ("codex", "opus"),
            ("grok", "軽い", "--escalate", "ci", "--ceiling", "難しい"),
        ]:
            result = self.invoke(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
