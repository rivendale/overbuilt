"""Shared test helpers for overbuilt unittest modules. Each repo() builds a tiny real git repository."""
import atexit
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MADE: list[Path] = []


def cleanup_made() -> None:
    while MADE:
        d = MADE.pop()
        shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink(missing_ok=True)


atexit.register(cleanup_made)


def repo(files: dict, change: dict) -> Path:
    d = Path(tempfile.mkdtemp(prefix="overbuilt-test-"))
    MADE.append(d)

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], cwd=d, check=True,
                       capture_output=True)

    def write(fs):
        for name, text in fs.items():
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(text)

    git("init", "-q", "-b", "main")
    write(files)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "change")
    write(change)
    git("add", "-A")
    git("commit", "-q", "-m", "change")
    return d


def commit(d: Path, message: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", message],
                   cwd=d, check=True, capture_output=True)


SHOP = "def free_shipping(total):\n    return total >= 100\n"
GOOD_TEST = ("import unittest\nfrom shop import free_shipping\n\n\nclass T(unittest.TestCase):\n"
             "    def test_boundary(self):\n        self.assertTrue(free_shipping(100))\n"
             "        self.assertFalse(free_shipping(99))\n\n\nunittest.main()\n")
WEAK_TEST = GOOD_TEST.replace("free_shipping(100)", "free_shipping(500)").replace("free_shipping(99)", "free_shipping(1)")
