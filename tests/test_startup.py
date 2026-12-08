import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class StartupTest(unittest.TestCase):
    def test_launchers_report_a_virtualenv_with_a_removed_interpreter(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(source / "scripts", root / "scripts")
            shutil.copy2(source / "start_pixelpet.command", root)

            venv_bin = root / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            (venv_bin / "python").symlink_to(root / "removed-python")
            entry_point = venv_bin / "pixelpet"
            entry_point.write_text(f"#!{venv_bin / 'python'}\n")
            entry_point.chmod(0o755)

            for launcher in ("start_pixelpet.command", "scripts/start_pixelpet.sh"):
                with self.subTest(launcher=launcher):
                    result = subprocess.run(
                        ["bash", str(root / launcher)],
                        cwd=root,
                        env={"PATH": os.defpath},
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("virtual environment is missing or unusable", result.stdout + result.stderr)
                    self.assertIn("python3 -m venv --clear .venv", result.stdout + result.stderr)
                    self.assertFalse((root / ".pixelpet" / "pixelpet.pid").exists())
