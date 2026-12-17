import tempfile
import unittest
import zipfile
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import export_source_zip

class TestExportZip(unittest.TestCase):
    def test_excludes_env_and_git(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out.zip"
            # run main with --out
            import subprocess, sys as _sys
            r = subprocess.run([_sys.executable, str(Path(__file__).resolve().parent.parent / "scripts" / "export_source_zip.py"), "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with zipfile.ZipFile(out) as zf:
                names = zf.namelist()
            self.assertTrue(all(n != ".env" and ".git/" not in n for n in names))
            self.assertTrue(all("trades_journal.csv" not in n for n in names))


if __name__ == "__main__":
    unittest.main(verbosity=2)