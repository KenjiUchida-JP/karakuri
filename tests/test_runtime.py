"""公式リリース情報を固定して、候補選定と既存の版の検査を確かめる。"""

import io
import json
import runpy
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "core/scripts/runtime"


class TestRuntime(unittest.TestCase):
    def invoke(self, args, *data, code=0):
        replies = [io.BytesIO(json.dumps(item).encode()) for item in data]
        out = io.StringIO()
        with (
            patch("urllib.request.urlopen", side_effect=replies),
            patch("sys.argv", [str(SCRIPT), *args]),
            redirect_stdout(out),
            self.assertRaises(SystemExit) as exit_call,
        ):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        self.assertEqual(exit_call.exception.code, code, out.getvalue())
        return json.loads(out.getvalue())

    def test_even_active_lts_and_numeric_patch(self):
        schedule = {
            "v20": {"lts": "2000-01-01", "end": "2002-01-01"},
            "v22": {"lts": "2001-01-01", "end": "2099-01-01"},
            "v23": {"lts": "2002-01-01", "end": "2099-01-01"},
            "v24": {"lts": "2098-01-01", "end": "2099-01-01"},
        }
        releases = [
            {"version": "v" + v, "lts": "LTS", "date": "2001-01-01"}
            for v in ("22.1.10", "22.1.9", "23.0.0", "24.0.0", "22.2.0-rc.1")
        ]
        result = self.invoke(["node", "--check", "22.1.9"], schedule, releases, code=1)
        self.assertEqual(result["recommended"], "22.1.10")
        self.assertEqual(result["status"], "update")
        self.assertEqual(
            self.invoke(["node", "--check", "20.1.1"], schedule, releases, code=1)[
                "status"
            ],
            "unsupported",
        )

    def test_python_existing_supported_branch(self):
        cycle = {
            "3.12": {"status": "security"},
            "3.13": {"status": "bugfix"},
            "3.14": {"status": "prerelease"},
        }
        versions = [
            {
                "name": "Python " + v,
                "is_published": True,
                "pre_release": False,
                "release_date": "2000-01-01T00:00:00Z",
            }
            for v in ("3.14.0", "3.13.1", "3.12.2", "3.13.3rc1")
        ]
        result = self.invoke(["python", "--check", "3.12.2"], cycle, versions)
        self.assertEqual(result["recommended"], "3.13.1")
        self.assertEqual(result["status"], "current")

    def test_missing_or_invalid_metadata_is_not_success(self):
        data: tuple
        for data in (({}, []), (None, [])):
            self.assertEqual(self.invoke(["node"], *data, code=2)["status"], "unknown")
