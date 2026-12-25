import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import make_patches


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


@unittest.skipUnless(shutil.which("git"), "git not available")
class MakePatchesTests(unittest.TestCase):
    def test_dual_artifacts(self):
        tmp = tempfile.mkdtemp(prefix="makepatches-test-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        base = os.path.join(tmp, "base")
        mod = os.path.join(tmp, "mod")
        repo = os.path.join(tmp, "repo")
        for d in (base, mod, repo):
            os.makedirs(d)
        write(os.path.join(base, "code.cpp"),
              "shared top\nSECRET_BASE_LINE_12345\nshared bottom\n")
        write(os.path.join(mod, "code.cpp"),
              "shared top\nOUR_ADDED_LINE\nshared bottom\n")
        # git repo snapshot of the base, then apply the modified content
        write(os.path.join(repo, "code.cpp"),
              "shared top\nSECRET_BASE_LINE_12345\nshared bottom\n")
        shutil.copytree(base, repo, dirs_exist_ok=True)
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "config", "user.email", "t@t"],
                       check=True)
        subprocess.run(["git", "-C", repo, "config", "user.name", "t"],
                       check=True)
        subprocess.run(["git", "-C", repo, "add", "."], check=True)
        subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "base"],
                       check=True)
        shutil.copy2(os.path.join(mod, "code.cpp"),
                     os.path.join(repo, "code.cpp"))

        pdiff_path = os.path.join(tmp, "changes.pdiff")
        local_path = os.path.join(tmp, "changes_local.patch")
        result = make_patches.make_patches(
            base, mod, pdiff_path, git_repo=repo, local_patch=local_path)

        pdiff_text = open(pdiff_path, encoding="utf-8").read()
        local_text = open(local_path, encoding="utf-8").read()
        # Shareable artifact: no base text, ours present, hash reported.
        self.assertNotIn("SECRET_BASE_LINE_12345", pdiff_text)
        self.assertIn("OUR_ADDED_LINE", pdiff_text)
        self.assertEqual(len(result["pdiff_sha256"]), 64)
        # Local artifact: normal diff, contains removed base text.
        self.assertIn("-SECRET_BASE_LINE_12345", local_text)
        self.assertIn("+OUR_ADDED_LINE", local_text)


if __name__ == "__main__":
    unittest.main()
