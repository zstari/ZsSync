"""Item 68/71: major-distribution requirement, stated everywhere.

External report 2026-12-25: on Linux Mint 21.3 the .deb install
fails because there is no python3-pyqt6 package. Zsolt's decision:
Ubuntu 24.04-based or newer on the major distributions. The
README (HU/EN), Help, package description and
installer must say so plainly, and install.sh must explain an
unavailable dependency instead of a raw apt error, copying nothing.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REAL_PYTHON = sys.executable


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class TestRequirementStated(unittest.TestCase):
    def test_version(self):
        self.assertEqual(core.__version__, "1.3.0")

    def test_readme_en(self):
        text = read("README.md")
        for needle in ("System requirements",
                       "major Linux distributions",
                       "Linux Mint\n22 or newer", "Kubuntu",
                       "Ubuntu 24.04-based or newer",
                       "Linux Mint 21.3",
                       "`python3-pyqt6`", "cannot be\ninstalled there"):
            self.assertIn(needle, text)

    def test_readme_hu(self):
        text = read("README.hu.md")
        for needle in ("Rendszerkövetelmény",
                       "nagy Linux disztribúciókon",
                       "Linux Mint 22 vagy",
                       "Kubuntu",
                       "Ubuntu 24.04 alapú vagy újabb",
                       "Linux Mint 21.3-on", "`python3-pyqt6`",
                       "nem\ntelepíthető"):
            self.assertIn(needle, text)

    def test_help_both_languages(self):
        app = read("zssync_app.py")
        for needle in ('"help_sec_requirements_title": '
                       '"Rendszerkövetelmény"',
                       '"help_sec_requirements_title": '
                       '"System requirements"',
                       "Linux Mint 22 vagy újabb",
                       "Linux Mint 22 or newer",
                       "Linux Mint 21.3-on",
                       "Linux Mint 21.3",
                       '("help_sec_requirements_title", '
                       '"help_sec_requirements_body")'):
            self.assertIn(needle, app)
        hu = core.STRINGS["hu"]["help_body"]
        en = core.STRINGS["en"]["help_body"]
        self.assertIn("RENDSZERKÖVETELMÉNY", hu)
        self.assertIn("nagy Linux disztribúciók", hu)
        self.assertIn("SYSTEM REQUIREMENTS", en)
        self.assertIn("major Linux distributions", en)

    def test_deb_description(self):
        build = read("packaging/build_deb.sh")
        self.assertIn("major Linux\n distributions", build)
        self.assertIn("nagy Linux disztribúciókra", build)


class TestInstallerUnavailableDependency(unittest.TestCase):
    """install.sh with PyQt6 missing and no apt candidate (Mint 21.3
    shape): plain bilingual explanation, exit 1, nothing copied."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zssync-req-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.fakebin = self.tmp / "bin"
        self.fakebin.mkdir()
        proc = self.tmp / "proc"
        proc.mkdir()
        self.proc = proc
        # python3: PyQt6 import fails, version check passes.
        self._stub("python3", f"""#!/bin/sh
if [ "$1" = "-c" ]; then
  case "$2" in *PyQt6*) exit 1;; esac
fi
exec {REAL_PYTHON} "$@"
""")
        self._stub("gio", "#!/bin/sh\nexit 0\n")
        self._stub("fusermount3", "#!/bin/sh\nexit 0\n")
        # apt-cache: package exists in the query but has no candidate,
        # exactly like python3-pyqt6 on Linux Mint 21.3.
        self._stub("apt-cache", """#!/bin/sh
echo "$2:"
echo "  Installed: (none)"
echo "  Candidate: (none)"
exit 0
""")
        self._stub("apt-get", "#!/bin/sh\nexit 0\n")
        self._stub("sudo", "#!/bin/sh\nexec \"$@\"\n")

    def _stub(self, name, text):
        path = self.fakebin / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def run_install(self, lang, *args):
        env = {"HOME": str(self.home),
               "PATH": f"{self.fakebin}:/usr/bin:/bin",
               "LANG": lang, "TMPDIR": str(self.tmp),
               "ZSSYNC_PROC_DIR": str(self.proc)}
        return subprocess.run(
            ["bash", str(ROOT / "install.sh"), *args],
            capture_output=True, text=True, env=env,
            cwd=str(self.tmp), timeout=120)

    def test_unavailable_pyqt6_english(self):
        res = self.run_install("en_US.UTF-8", "--yes")
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("not available on this system", out)
        self.assertIn("python3-pyqt6", out)
        self.assertIn("Linux Mint 22 or newer", out)
        self.assertIn("Linux Mint 21.3", out)
        self.assertIn("Nothing was copied", out)
        self.assertFalse(
            (self.home / ".local" / "lib" / "zssync").exists())

    def test_unavailable_pyqt6_hungarian(self):
        res = self.run_install("hu_HU.UTF-8", "--yes")
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("nem érhetők el ezen a rendszeren", out)
        self.assertIn("Linux Mint 22 vagy újabb", out)
        self.assertIn("Semmit nem másoltam", out)
        self.assertFalse(
            (self.home / ".local" / "lib" / "zssync").exists())

    def test_dry_run_reports_and_copies_nothing(self):
        res = self.run_install("en_US.UTF-8", "--dry-run")
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("a real install would stop here", out)
        self.assertEqual(list(self.home.rglob("*")), [])


if __name__ == "__main__":
    unittest.main()
