"""links.py leaves out files that git ignores. Run: python -m unittest discover -s tests"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LINKS = Path(__file__).resolve().parent.parent / "scripts" / "links.py"

# Isolate every git call from the caller's repository and from a contributor's own git config:
# a stray GIT_DIR could make git write the caller's index, and a global excludes file would
# change which fixtures count as ignored.
GIT_ENV = dict(os.environ)
for _var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
             "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
             "GIT_NAMESPACE", "GIT_PREFIX"):
    GIT_ENV.pop(_var, None)
GIT_ENV["GIT_CONFIG_NOSYSTEM"] = "1"
GIT_ENV["GIT_CONFIG_GLOBAL"] = os.devnull

_spec = importlib.util.spec_from_file_location("links", LINKS)
links = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(links)


def run(root, *args, env=None):
    return subprocess.run([sys.executable, "-I", str(LINKS), str(root), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          env=GIT_ENV if env is None else env)


def workspace(tmp):
    root = Path(tmp)
    (root / "AGENTS.md").write_text("# Entry\n\n[ok](notes.md)\n", encoding="utf-8")
    (root / "notes.md").write_text("# Notes\n", encoding="utf-8")
    (root / "build").mkdir()
    (root / "build" / "draft.md").write_text("# Draft\n\n[gone](missing.md)\n", encoding="utf-8")
    (root / "scratch.md").write_text("# Scratch\n\n[gone](missing.md)\n", encoding="utf-8")
    (root / ".gitignore").write_text("build/\nscratch.md\n", encoding="utf-8")
    return root


@unittest.skipUnless(shutil.which("git"), "git not installed")
class IgnoredFiles(unittest.TestCase):
    def test_ignored_files_are_not_checked_in_a_git_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=GIT_ENV)
            r = run(root)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("2 files", r.stdout)

    def test_a_tracked_file_is_checked_even_if_it_matches_gitignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=GIT_ENV)
            subprocess.run(["git", "-C", str(root), "add", "-f", "scratch.md"], check=True,
                           env=GIT_ENV)
            r = run(root)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("scratch.md: missing.md", r.stdout)

    @unittest.skipUnless(os.name == "posix", "surrogateescape is POSIX-specific")
    def test_non_utf8_filename_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A filename with a non-UTF-8 byte: pathlib keeps it as a lone surrogate, so building
            # the check-ignore payload must use the filesystem encoding rather than UTF-8.
            weird = Path(tmp) / os.fsdecode(b"caf\xe9.md")
            self.assertEqual(links.git_ignored(Path(tmp), [weird]), set())

    def test_a_stray_git_dir_does_not_hide_a_tracked_file(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            root = workspace(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=GIT_ENV)
            subprocess.run(["git", "-C", str(root), "add", "-f", "scratch.md"], check=True,
                           env=GIT_ENV)
            subprocess.run(["git", "init", "-q", other], check=True, env=GIT_ENV)
            env = dict(GIT_ENV, GIT_DIR=str(Path(other) / ".git"))
            r = run(root, env=env)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("scratch.md: missing.md", r.stdout)

    def test_an_alternate_index_keeps_a_tracked_file_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=GIT_ENV)
            alt = Path(tmp) / ".git" / "index-alt"
            env = dict(GIT_ENV, GIT_INDEX_FILE=str(alt))
            subprocess.run(["git", "-C", str(root), "add", "-f", "scratch.md"],
                           check=True, env=env)
            r = run(root, env=env)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("scratch.md: missing.md", r.stdout)
            self.assertIn("GIT_INDEX_FILE", r.stderr)

    def test_an_alternate_index_inside_root_is_kept_with_git_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=GIT_ENV)
            alt = Path(tmp) / ".git" / "index-alt"
            env = dict(GIT_ENV, GIT_DIR=str(Path(tmp) / ".git"), GIT_INDEX_FILE=str(alt))
            subprocess.run(["git", "-C", str(root), "add", "-f", "scratch.md"],
                           check=True, env=env)
            r = run(root, env=env)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("scratch.md: missing.md", r.stdout)
            self.assertIn("GIT_INDEX_FILE", r.stderr)

    def test_a_foreign_alternate_index_is_not_used(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            root = workspace(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=GIT_ENV)
            subprocess.run(["git", "-C", str(root), "add", "-f", "scratch.md"],
                           check=True, env=GIT_ENV)
            subprocess.run(["git", "init", "-q", other], check=True, env=GIT_ENV)
            foreign = Path(other) / ".git" / "index-alt"
            subprocess.run(["git", "-C", other, "read-tree", "--empty"], check=True,
                           env=dict(GIT_ENV, GIT_INDEX_FILE=str(foreign)))
            r = run(root, env=dict(GIT_ENV, GIT_INDEX_FILE=str(foreign)))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("scratch.md: missing.md", r.stdout)

    def test_graph_reports_git_ignored_files_it_omits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=GIT_ENV)
            graph = Path(tmp) / "graph.jsonl"
            r = run(root, "--graph", str(graph))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("omitted from the graph", r.stderr)
            self.assertIn("build/draft.md", r.stderr)

    def test_outside_a_git_repo_every_file_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            r = run(root)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("4 files", r.stdout)


if __name__ == "__main__":
    unittest.main()
