"""Runs the tracker script's JavaScript tests with Node when it is installed."""

import shutil
import subprocess
from pathlib import Path
from unittest import SkipTest, TestCase

JS_TEST = Path(__file__).resolve().parent / "js" / "signalor.test.mjs"
TIMEOUT_SECONDS = 60


class TrackerScriptTests(TestCase):
    def test_the_script_behaves_in_a_browser_like_context(self):
        node = shutil.which("node")
        if not node:
            raise SkipTest("node is not installed")
        result = subprocess.run(  # noqa: S603 - fixed arguments, no user input
            [node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=TIMEOUT_SECONDS
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
