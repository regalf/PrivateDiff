#!/usr/bin/env python3
"""PrivateDiff: hash-based patch format and tool.

A .pdiff file contains only:
  - relative file paths
  - line numbers/counts
  - SHA-256 hashes of removed segments and of neighbouring anchor lines
  - the added lines (our own code)

It never contains removed or context lines from the base tree, so a patch can
be reviewed/shared without reproducing base-tree text.  The recipient still
needs a legitimate copy of the base tree: hashes let the tool verify that
the base matches what the patch was made against (and relocate hunks when
line numbers drift), without embedding the original text.
"""
import argparse
import difflib
import hashlib
import os
import sys

HEADER = "PRIVATEDIFF/1 sha256"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
SKIP_DIRS = {".git", ".svn", "__pycache__"}


class PatchError(Exception):
    pass


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def segment_hash(lines):
    return sha256_hex(b"".join(lines))


def anchor_hash(line):
    return sha256_hex(line)


def is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def read_lines(path):
    with open(path, "rb") as f:
        return f.read().splitlines(True)


def collect_files(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out[rel] = full
    return out


# ---------------------------------------------------------------- diff

def make_diff(base_dir, mod_dir):
    base_files = collect_files(base_dir)
    mod_files = collect_files(mod_dir)
    out = [HEADER]
    all_paths = sorted(set(base_files) | set(mod_files))
    for rel in all_paths:
        bp = base_files.get(rel)
        mp = mod_files.get(rel)
        if bp and not mp:
            data = read_bytes(bp)
            out.append(f"@deletefile {rel} sha256={sha256_hex(data)}")
            continue
        if mp and not bp:
            data = read_bytes(mp)
            if is_binary(data):
                out.append(f"@binary-new {rel} sha256={sha256_hex(data)}")
                continue
            out.append(f"@newfile {rel} lines={len(data.splitlines(True))}")
            for ln in data.splitlines(True):
                out.append("+" + ln.decode("utf-8", "surrogateescape").rstrip("\n"))
                if not ln.endswith(b"\n"):
                    out.append("\\ No newline at end of file")
            continue
        a_data = read_bytes(bp)
        b_data = read_bytes(mp)
        if a_data == b_data:
            continue
        if is_binary(a_data) or is_binary(b_data):
            out.append(f"@binary {rel} old_sha256={sha256_hex(a_data)} new_sha256={sha256_hex(b_data)}")
            continue
        a = a_data.splitlines(True)
        b = b_data.splitlines(True)
        out.append(f"@file {rel}")
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            removed = a[i1:i2]
            added = b[j1:j2]
            prev = anchor_hash(a[i1 - 1]) if i1 > 0 else "START"
            nxt = anchor_hash(a[i2]) if i2 < len(a) else "EOF"
            out.append(
                f"@hunk at={i1} del={len(removed)} sha256={segment_hash(removed)} "
                f"prev={prev} next={nxt}"
            )
            for ln in added:
                out.append("+" + ln.decode("utf-8", "surrogateescape").rstrip("\n"))
                if not ln.endswith(b"\n"):
                    out.append("\\ No newline at end of file")
    out.append("@end")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- parse

class Hunk:
    __slots__ = ("at", "delete", "sha", "prev", "next", "added")

    def __init__(self, at, delete, sha, prev, nxt, added):
        self.at = at
        self.delete = delete
        self.sha = sha
        self.prev = prev
        self.next = nxt
        self.added = added


def parse_patch(text):
    lines = text.split("\n")
    if not lines or lines[0].strip() != HEADER:
        raise PatchError(f"not a PrivateDiff patch (missing header '{HEADER}')")
    files = []  # list of (kind, path, payload)
    i = 1
    n = len(lines)
    while i < n:
        line = lines[i]
        if line.startswith("@end"):
            break
        if line.startswith("@deletefile "):
            parts = line.split()
            path = parts[1]
            sha = parts[2].split("=", 1)[1]
            files.append(("deletefile", path, sha))
            i += 1
            continue
        if line.startswith("@binary"):
            files.append(("binary", line, None))
            i += 1
            continue
        if line.startswith("@newfile "):
            path = line.split()[1]
            i += 1
            added = []
            while i < n and lines[i].startswith("+"):
                ln = lines[i][1:]
                i += 1
                if i < n and lines[i].startswith("\\ No newline"):
                    added.append(ln.encode("utf-8", "surrogateescape"))
                    i += 1
                else:
                    added.append((ln + "\n").encode("utf-8", "surrogateescape"))
            files.append(("newfile", path, added))
            continue
        if line.startswith("@file "):
            path = line[len("@file "):].strip()
            i += 1
            hunks = []
            while i < n and lines[i].startswith("@hunk "):
                meta = dict(kv.split("=", 1) for kv in lines[i].split()[1:])
                i += 1
                added = []
                while i < n and lines[i].startswith("+"):
                    ln = lines[i][1:]
                    i += 1
                    if i < n and lines[i].startswith("\\ No newline"):
                        added.append(ln.encode("utf-8", "surrogateescape"))
                        i += 1
                    else:
                        added.append((ln + "\n").encode("utf-8", "surrogateescape"))
                hunks.append(Hunk(int(meta["at"]), int(meta["del"]), meta["sha256"],
                                  meta["prev"], meta["next"], added))
            files.append(("file", path, hunks))
            continue
        raise PatchError(f"line {i+1}: unrecognized patch line: {line[:80]!r}")
    return files


# ---------------------------------------------------------------- apply

def anchor_ok(lines, idx, delete_count, prev, nxt):
    if prev == "START":
        if idx != 0:
            return False
    elif idx == 0 or anchor_hash(lines[idx - 1]) != prev:
        return False
    after = idx + delete_count
    if nxt == "EOF":
        if after != len(lines):
            return False
    elif after >= len(lines) or anchor_hash(lines[after]) != nxt:
        return False
    return True


def find_candidates(lines, hunk):
    cands = []
    if hunk.delete > 0:
        first = lines[0] if lines else None
        for idx in range(0, len(lines) - hunk.delete + 1):
            if segment_hash(lines[idx:idx + hunk.delete]) == hunk.sha:
                if anchor_ok(lines, idx, hunk.delete, hunk.prev, hunk.next):
                    cands.append(idx)
    else:
        for idx in range(0, len(lines) + 1):
            if anchor_ok(lines, idx, hunk.delete, hunk.prev, hunk.next):
                cands.append(idx)
    return cands


def apply_patch(patch_text, target_dir, dry_run=False):
    entries = parse_patch(patch_text)
    # Phase 1: compute and validate everything in memory.
    results = {}  # abspath -> bytes or None(delete)
    report = []
    for kind, path, payload in entries:
        if kind == "binary":
            raise PatchError(f"unsupported binary change in patch: {path}")
        full = os.path.join(target_dir, *path.split("/"))
        if kind == "deletefile":
            if not os.path.isfile(full):
                raise PatchError(f"{path}: file to delete not found")
            data = read_bytes(full)
            if sha256_hex(data) != payload:
                raise PatchError(f"{path}: deletefile hash mismatch")
            results[full] = None
            report.append(f"delete {path}")
        elif kind == "newfile":
            if os.path.exists(full):
                raise PatchError(f"{path}: newfile target already exists")
            results[full] = b"".join(payload)
            report.append(f"new {path} ({len(payload)} lines)")
        else:
            if not os.path.isfile(full):
                raise PatchError(f"{path}: file not found")
            lines = read_lines(full)
            hunks = sorted(payload, key=lambda h: h.at, reverse=True)
            relocated = 0
            for h in hunks:
                exact_ok = (
                    0 <= h.at <= len(lines) - h.delete
                    and segment_hash(lines[h.at:h.at + h.delete]) == h.sha
                    and anchor_ok(lines, h.at, h.delete, h.prev, h.next)
                )
                if exact_ok:
                    idx = h.at
                else:
                    cands = find_candidates(lines, h)
                    if len(cands) != 1:
                        raise PatchError(
                            f"{path}: hunk at={h.at} del={h.delete} cannot be located "
                            f"uniquely (candidates={cands}); base tree differs from patch origin"
                        )
                    idx = cands[0]
                    relocated += 1
                lines[idx:idx + h.delete] = h.added
            results[full] = b"".join(lines)
            report.append(f"patch {path}: {len(hunks)} hunk(s)"
                          + (f", {relocated} relocated" if relocated else ""))
    # Phase 2: write.
    if not dry_run:
        for full, data in results.items():
            if data is None:
                os.remove(full)
            else:
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "wb") as f:
                    f.write(data)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="privatediff", description="Hash-based private patch tool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("diff", help="create a .pdiff from base and modified trees")
    d.add_argument("base")
    d.add_argument("modified")
    d.add_argument("-o", "--output", default=None)
    for name in ("apply", "check"):
        p = sub.add_parser(name, help=f"{name} a .pdiff to a tree")
        p.add_argument("patch")
        p.add_argument("target")
    args = ap.parse_args(argv)

    if args.cmd == "diff":
        text = make_diff(args.base, args.modified)
        if args.output:
            with open(args.output, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
                f.write(text)
            print(f"wrote {args.output}")
        else:
            sys.stdout.write(text)
        return 0

    with open(args.patch, "r", encoding="utf-8", errors="surrogateescape") as f:
        text = f.read()
    dry = args.cmd == "check"
    try:
        report = apply_patch(text, args.target, dry_run=dry)
    except PatchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for line in report:
        print(line)
    print(("CHECK OK" if dry else "APPLIED OK") + f" ({len(report)} file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
