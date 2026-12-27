import base64
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import privatediff


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as f:
        f.write(data)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class PrivateDiffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="privatediff-test-")
        self.base = os.path.join(self.tmp, "base")
        self.mod = os.path.join(self.tmp, "mod")
        self.target = os.path.join(self.tmp, "target")
        for d in (self.base, self.mod, self.target):
            os.makedirs(d)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_sample(self):
        write(os.path.join(self.base, "code.cpp"),
              "line one\n"
              "SECRET_BASE_LINE_12345\n"
              "context sentinel stays\n"
              "to be deleted line\n"
              "last line\n")
        write(os.path.join(self.mod, "code.cpp"),
              "line one\n"
              "OUR_ADDED_LINE\n"
              "context sentinel stays\n"
              "last line\n"
              "tail added\n")
        shutil.copytree(self.base, self.target, dirs_exist_ok=True)

    def test_roundtrip_patch_contains_no_base_text(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod)
        self.assertNotIn("SECRET_BASE_LINE_12345", patch)
        self.assertNotIn("to be deleted line", patch)
        self.assertNotIn("context sentinel stays", patch)
        self.assertIn("OUR_ADDED_LINE", patch)
        report = privatediff.apply_patch(patch, self.target)
        self.assertEqual(read_bytes(os.path.join(self.target, "code.cpp")),
                         read_bytes(os.path.join(self.mod, "code.cpp")))

    def test_relocation_when_lines_shifted(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod)
        target_file = os.path.join(self.target, "code.cpp")
        write(target_file,
              b"extra header line A\n"
              b"extra header line B\n"
              + read_bytes(target_file))
        report = privatediff.apply_patch(patch, self.target)
        self.assertTrue(any("relocated" in r for r in report), report)
        expected = ("extra header line A\nextra header line B\n"
                    + read_bytes(os.path.join(self.mod, "code.cpp")).decode())
        self.assertEqual(read_bytes(target_file).decode(), expected)

    def test_tampered_base_fails_atomically(self):
        self.make_sample()
        write(os.path.join(self.base, "other.txt"), "other base\n")
        write(os.path.join(self.mod, "other.txt"), "other changed\n")
        shutil.copytree(self.base, self.target, dirs_exist_ok=True)
        patch = privatediff.make_diff(self.base, self.mod)
        # tamper a line that a hunk expects to delete in code.cpp
        target_code = os.path.join(self.target, "code.cpp")
        original = read_bytes(target_code)
        write(target_code, original.decode().replace(
            "SECRET_BASE_LINE_12345", "tampered line"))
        before = read_bytes(target_code)
        other_before = read_bytes(os.path.join(self.target, "other.txt"))
        with self.assertRaises(privatediff.PatchError):
            privatediff.apply_patch(patch, self.target)
        self.assertEqual(read_bytes(target_code), before)
        self.assertEqual(read_bytes(os.path.join(self.target, "other.txt")),
                         other_before)

    def test_new_and_deleted_files(self):
        write(os.path.join(self.base, "gone.txt"), "bye\n")
        write(os.path.join(self.mod, "newdir", "new.txt"), "hello\n")
        shutil.copytree(self.base, self.target, dirs_exist_ok=True)
        patch = privatediff.make_diff(self.base, self.mod)
        privatediff.apply_patch(patch, self.target)
        self.assertFalse(os.path.exists(os.path.join(self.target, "gone.txt")))
        self.assertEqual(read_bytes(os.path.join(
            self.target, "newdir", "new.txt")),
            read_bytes(os.path.join(self.mod, "newdir", "new.txt")))

    def test_canonical_fallback_line_endings_and_trailing_space(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod)
        target_file = os.path.join(self.target, "code.cpp")
        data = read_bytes(target_file)
        data = data.replace(b"\r\n", b"\n")
        data = data.replace(b"SECRET_BASE_LINE_12345\n",
                            b"SECRET_BASE_LINE_12345   \n")
        write(target_file, data)
        report = privatediff.apply_patch(patch, self.target)
        self.assertTrue(any("canonical" in r for r in report), report)
        result = read_bytes(target_file).decode().replace("\r\n", "\n")
        expected = read_bytes(os.path.join(self.mod, "code.cpp")).decode().replace("\r\n", "\n")
        self.assertEqual(result, expected)

    def test_prefix_hint_opt_in(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod, prefix_chars=8)
        self.assertIn("hint=", patch)
        self.assertNotIn("SECRET_BASE_LINE_12345", patch)
        hints = [base64.b64decode(ln.rsplit("hint=", 1)[1])
                 for ln in patch.splitlines() if " hint=" in ln]
        self.assertIn(b"SECRET_B", hints)
        privatediff.apply_patch(patch, self.target)
        self.assertEqual(read_bytes(os.path.join(self.target, "code.cpp")),
                         read_bytes(os.path.join(self.mod, "code.cpp")))

    def test_exclude_patterns(self):
        self.make_sample()
        write(os.path.join(self.base, "compilati", "junk.txt"), "junk base\n")
        write(os.path.join(self.mod, "compilati", "junk.txt"), "junk changed\n")
        write(os.path.join(self.mod, "compilati", "extra.txt"), "extra\n")
        patch = privatediff.make_diff(self.base, self.mod,
                                      excludes=["compilati"])
        self.assertNotIn("compilati", patch)
        self.assertNotIn("junk changed", patch)
        privatediff.apply_patch(patch, self.target)
        self.assertEqual(read_bytes(os.path.join(self.target, "code.cpp")),
                         read_bytes(os.path.join(self.mod, "code.cpp")))
        self.assertFalse(os.path.exists(os.path.join(self.target, "compilati")))

    def test_pdiffignore_extensions_and_dirs(self):
        self.make_sample()
        ignore = "# comment\n*.log\nbuild/\nsecret.txt\n"
        for d in (self.base, self.mod):
            write(os.path.join(d, privatediff.PDIFFIGNORE), ignore)
            write(os.path.join(d, "debug.log"), "log in both\n")
            write(os.path.join(d, "build", "out.txt"), "build out\n")
        write(os.path.join(self.mod, "debug.log"), "log changed\n")
        write(os.path.join(self.mod, "build", "out.txt"), "build changed\n")
        write(os.path.join(self.mod, "build", "new.txt"), "new build file\n")
        write(os.path.join(self.mod, "secret.txt"), "only in mod\n")
        patch = privatediff.make_diff(self.base, self.mod)
        self.assertNotIn("debug.log", patch)
        self.assertNotIn("build/out.txt", patch)
        self.assertNotIn("build/new.txt", patch)
        self.assertNotIn("secret.txt", patch)
        self.assertNotIn(privatediff.PDIFFIGNORE, patch)
        privatediff.apply_patch(patch, self.target)
        self.assertEqual(read_bytes(os.path.join(self.target, "code.cpp")),
                         read_bytes(os.path.join(self.mod, "code.cpp")))
        self.assertFalse(os.path.exists(os.path.join(self.target, "debug.log")))

    def test_pdiffignore_nested_and_negation(self):
        self.make_sample()
        for d in (self.base, self.mod):
            write(os.path.join(d, "sub", privatediff.PDIFFIGNORE),
                  "*.tmp\n!keep.tmp\n")
            write(os.path.join(d, "sub", "drop.tmp"), "drop base\n")
            write(os.path.join(d, "sub", "keep.tmp"), "keep base\n")
        write(os.path.join(self.mod, "sub", "drop.tmp"), "drop changed\n")
        write(os.path.join(self.mod, "sub", "keep.tmp"), "keep changed\n")
        patch = privatediff.make_diff(self.base, self.mod)
        self.assertNotIn("drop.tmp", patch)
        self.assertIn("sub/keep.tmp", patch)
        shutil.copytree(self.base, self.target, dirs_exist_ok=True)
        privatediff.apply_patch(patch, self.target)
        self.assertEqual(read_bytes(os.path.join(self.target, "sub", "keep.tmp")),
                         read_bytes(os.path.join(self.mod, "sub", "keep.tmp")))
        self.assertEqual(read_bytes(os.path.join(self.target, "sub", "drop.tmp")).replace(b"\r\n", b"\n"),
                         b"drop base\n")

    def test_dotgit_file_from_worktree_is_skipped(self):
        self.make_sample()
        write(os.path.join(self.base, ".git"), "gitdir: ../base/.git/worktrees/base\n")
        write(os.path.join(self.mod, ".git"), "gitdir: ../base/.git/worktrees/mod\n")
        patch = privatediff.make_diff(self.base, self.mod)
        self.assertNotIn("@file .git", patch)
        self.assertNotIn("worktrees/mod", patch)

    def test_progress_callback_reports_phases(self):
        self.make_sample()
        messages = []
        patch = privatediff.make_diff(self.base, self.mod,
                                      progress=messages.append)
        self.assertTrue(any("collecting base" in m for m in messages), messages)
        self.assertTrue(any("diffing" in m for m in messages), messages)
        self.assertTrue(any("diff complete" in m for m in messages), messages)
        self.assertIn("OUR_ADDED_LINE", patch)

    def test_parallel_diff_matches_sequential(self):
        self.make_sample()
        for i in range(30):
            write(os.path.join(self.base, f"f{i}.txt"), f"alpha{i}\nbeta\n")
            write(os.path.join(self.mod, f"f{i}.txt"), f"alpha{i}\nchanged\n")
        seq = privatediff.make_diff(self.base, self.mod, jobs=1)
        par = privatediff.make_diff(self.base, self.mod, jobs=4)
        self.assertEqual(seq, par)
        # collect_files agrees too
        a = privatediff.collect_files(self.base, jobs=1)
        b = privatediff.collect_files(self.base, jobs=4)
        self.assertEqual({k for k in a}, {k for k in b})

    def test_parallel_apply_matches_sequential(self):
        self.make_sample()
        for i in range(20):
            write(os.path.join(self.base, f"g{i}.txt"), f"one{i}\ntwo\n")
            write(os.path.join(self.mod, f"g{i}.txt"), f"one{i}\nthree\n")
        patch = privatediff.make_diff(self.base, self.mod)
        t1 = os.path.join(self.tmp, "tseq")
        t2 = os.path.join(self.tmp, "tpar")
        shutil.copytree(self.base, t1)
        shutil.copytree(self.base, t2)
        r1 = privatediff.apply_patch(patch, t1, jobs=1)
        r2 = privatediff.apply_patch(patch, t2, jobs=4)
        self.assertEqual(r1, r2)
        for rel in ("code.cpp", "g0.txt", "g19.txt"):
            self.assertEqual(read_bytes(os.path.join(t1, rel)),
                             read_bytes(os.path.join(t2, rel)))
            self.assertEqual(read_bytes(os.path.join(t1, rel)),
                             read_bytes(os.path.join(self.mod, rel)))

    def test_apply_progress_callback(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod)
        shutil.copytree(self.base, self.target, dirs_exist_ok=True)
        messages = []
        privatediff.apply_patch(patch, self.target, progress=messages.append)
        self.assertTrue(any("applying patch" in m for m in messages), messages)
        self.assertTrue(any("writing" in m for m in messages), messages)

    def test_streaming_apply_matches_sequential(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod)
        t1 = os.path.join(self.tmp, "tseq")
        t2 = os.path.join(self.tmp, "tstr")
        shutil.copytree(self.base, t1)
        shutil.copytree(self.base, t2)
        r1 = privatediff.apply_patch(patch, t1, jobs=1)
        r2 = privatediff.apply_patch(patch, t2, jobs=4, streaming=True)
        self.assertEqual(r1, r2)
        self.assertEqual(read_bytes(os.path.join(t1, "code.cpp")),
                         read_bytes(os.path.join(t2, "code.cpp")))

    def test_streaming_writes_before_later_failure(self):
        write(os.path.join(self.base, "a_good.txt"), "good\n")
        write(os.path.join(self.base, "z_bad.txt"), "bad\n")
        write(os.path.join(self.mod, "a_good.txt"), "good changed\n")
        write(os.path.join(self.mod, "z_bad.txt"), "bad changed\n")
        patch = privatediff.make_diff(self.base, self.mod)
        # streaming (jobs=1 for deterministic order): first file written, then failure
        t1 = os.path.join(self.tmp, "tstrfail")
        shutil.copytree(self.base, t1)
        write(os.path.join(t1, "z_bad.txt"), "tampered\n")
        with self.assertRaises(privatediff.PatchError):
            privatediff.apply_patch(patch, t1, jobs=1, streaming=True)
        self.assertEqual(read_bytes(os.path.join(t1, "a_good.txt")).replace(b"\r\n", b"\n"),
                         b"good changed\n")
        # atomic (default): nothing written on failure
        t2 = os.path.join(self.tmp, "tatomicfail")
        shutil.copytree(self.base, t2)
        write(os.path.join(t2, "z_bad.txt"), "tampered\n")
        with self.assertRaises(privatediff.PatchError):
            privatediff.apply_patch(patch, t2, jobs=1)
        self.assertEqual(read_bytes(os.path.join(t2, "a_good.txt")).replace(b"\r\n", b"\n"),
                         b"good\n")

    def test_check_is_dry_run(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod)
        target_file = os.path.join(self.target, "code.cpp")
        before = read_bytes(target_file)
        privatediff.apply_patch(patch, self.target, dry_run=True)
        self.assertEqual(read_bytes(target_file), before)


if __name__ == "__main__":
    unittest.main()
