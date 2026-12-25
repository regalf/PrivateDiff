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

    def test_check_is_dry_run(self):
        self.make_sample()
        patch = privatediff.make_diff(self.base, self.mod)
        target_file = os.path.join(self.target, "code.cpp")
        before = read_bytes(target_file)
        privatediff.apply_patch(patch, self.target, dry_run=True)
        self.assertEqual(read_bytes(target_file), before)


if __name__ == "__main__":
    unittest.main()
