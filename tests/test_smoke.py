"""Verify the starter package's command-line entry point."""

import subprocess
import sys
import unittest


class StarterSmokeTest(unittest.TestCase):
    def test_module_entry_point(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "complaint_router"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Bank LLC complaint router is ready.\n")
        self.assertEqual(result.stderr, "")
