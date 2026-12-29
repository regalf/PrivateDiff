#!/usr/bin/env python3
"""PrivateDiff: hash-based patch format and tool.

A .pdiff file contains only:
  - relative file paths
  - line numbers/counts
  - SHA-256 hashes of removed segments and of neighbouring anchor lines
  - canonical SHA-256 hashes (CRLF/spacing-normalized) as a fallback match
  - the added lines (our own code)

It never contains removed or context lines from the base tree, so a patch can
be reviewed/shared without reproducing base-tree text.  The recipient still
needs a legitimate copy of the base tree: hashes let the tool verify that
the base matches what the patch was made against (and relocate hunks when
line numbers drift), without embedding the original text.
"""
import argparse
import base64
import difflib
import fnmatch
import hashlib
import os
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait

HEADER = "PRIVATEDIFF/1 sha256"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
SKIP_DIRS = {".git", ".svn", "__pycache__"}
PDIFFIGNORE = ".pdiffignore"


class PatchError(Exception):
    pass


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def segment_hash(lines):
    return sha256_hex(b"".join(lines))


def anchor_hash(line):
    return sha256_hex(line)


def canonical_line(line: bytes) -> bytes:
    return line.rstrip(b"\r\n").rstrip(b" \t")


def canonical_segment_hash(lines):
    return sha256_hex(b"".join(canonical_line(ln) + b"\n" for ln in lines))


def canonical_anchor_hash(line):
    return sha256_hex(canonical_line(line) + b"\n")


def is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def read_lines(path):
    with open(path, "rb") as f:
        return f.read().splitlines(True)


def _is_excluded(rel, excludes):
    for pat in excludes:
        p = pat.rstrip("/")
        if rel == p or rel.startswith(p + "/") or fnmatch.fnmatch(rel, pat):
            return True
        if fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pat):
            return True
    return False


def _load_pdiffignore_lines(dirpath):
    path = os.path.join(dirpath, PDIFFIGNORE)
    if not os.path.isfile(path):
        return []
    lines = []
    with open(path, "r", encoding="utf-8", errors="surrogateescape") as f:
        for raw in f.read().splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            lines.append(line)
    return lines


def _parse_ignore_pattern(line):
    # -> (negated, dir_only, anchored, pattern)
    negated = line.startswith("!")
    if negated:
        line = line[1:]
    dir_only = line.endswith("/")
    if dir_only:
        line = line[:-1]
    anchored = "/" in line
    if line.startswith("/"):
        line = line[1:]
        anchored = True
    return (negated, dir_only, anchored, line)


def _ignore_candidate_matches(pattern, anchored, cand):
    if anchored:
        return fnmatch.fnmatch(cand, pattern)
    return fnmatch.fnmatch(cand.rsplit("/", 1)[-1], pattern)


def _pattern_matches(base_rel, parsed, rel, is_dir):
    negated, dir_only, anchored, pattern = parsed
    if base_rel:
        if rel == base_rel:
            sub = ""
        elif rel.startswith(base_rel + "/"):
            sub = rel[len(base_rel) + 1:]
        else:
            return False
    else:
        sub = rel
    if not sub:
        return False
    parts = sub.split("/")
    # Ancestor directories of the candidate always count as directories.
    for i in range(1, len(parts)):
        if _ignore_candidate_matches(pattern, anchored, "/".join(parts[:i])):
            return True
    if dir_only and not is_dir:
        return False
    return _ignore_candidate_matches(pattern, anchored, sub)


def _is_ignored(rel, is_dir, stack):
    ignored = False
    for base_rel, patterns in stack:
        for parsed in patterns:
            if _pattern_matches(base_rel, parsed, rel, is_dir):
                ignored = not parsed[0]
    return ignored


def _default_jobs(jobs):
    if jobs and jobs > 0:
        return int(jobs)
    env = os.environ.get("PRIVATEDIFF_JOBS")
    if env:
        try:
            v = int(env)
            if v > 0:
                return v
        except ValueError:
            pass
    return max(1, min(8, os.cpu_count() or 4))


def collect_files(root, excludes=(), root_ignore_lines=(), progress=None, jobs=0):
    out = {}
    scanned = [0]
    initial = []
    if root_ignore_lines:
        initial.append(("", [_parse_ignore_pattern(ln) for ln in root_ignore_lines]))
    workers = _default_jobs(jobs)
    if workers > 1:
        def scan_one(dir_full, rel_dir, stack):
            lines = _load_pdiffignore_lines(dir_full)
            if lines:
                stack = stack + [(rel_dir, [_parse_ignore_pattern(ln) for ln in lines])]
            subdirs = []
            files = []
            try:
                entries = sorted(os.scandir(dir_full), key=lambda e: e.name)
            except OSError:
                return subdirs, files
            for entry in entries:
                if entry.name in SKIP_DIRS or entry.name == PDIFFIGNORE:
                    continue
                rel = entry.name if not rel_dir else rel_dir + "/" + entry.name
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    continue
                if _is_excluded(rel, excludes):
                    continue
                if _is_ignored(rel, is_dir, stack):
                    continue
                if is_dir:
                    subdirs.append((entry.path, rel, stack))
                else:
                    files.append((rel, entry.path))
            return subdirs, files

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(scan_one, root, "", initial): None}
            reported = 0
            while futures:
                done, _ = wait(list(futures), return_when=FIRST_COMPLETED)
                for fut in done:
                    del futures[fut]
                    subdirs, files = fut.result()
                    for rel, full in files:
                        out[rel] = full
                    for sd in subdirs:
                        futures[ex.submit(scan_one, *sd)] = None
                    if progress is not None and len(out) - reported >= 5000:
                        progress(f"  scanning... ({len(out)} files collected)")
                        reported = len(out)
        return out

    def walk(dir_full, rel_dir, stack):
        lines = _load_pdiffignore_lines(dir_full)
        if lines:
            stack = stack + [(rel_dir, [_parse_ignore_pattern(ln) for ln in lines])]
        try:
            entries = sorted(os.scandir(dir_full), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            scanned[0] += 1
            if progress is not None and scanned[0] % 5000 == 0:
                rel_now = entry.name if not rel_dir else rel_dir + "/" + entry.name
                progress(f"  scanning {rel_now} ({scanned[0]} entries)")
            if entry.name in SKIP_DIRS or entry.name == PDIFFIGNORE:
                continue
            rel = entry.name if not rel_dir else rel_dir + "/" + entry.name
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            if _is_excluded(rel, excludes):
                continue
            if _is_ignored(rel, is_dir, stack):
                continue
            if is_dir:
                walk(entry.path, rel, stack)
            else:
                out[rel] = entry.path

    walk(root, "", initial)
    return out


# ---------------------------------------------------------------- diff

def make_diff(base_dir, mod_dir, prefix_chars=0, excludes=(), progress=None, jobs=0):
    # Root .pdiffignore rules from either tree apply to both sides, so a
    # file ignored only on one side does not show up as added/deleted.
    root_ignore = (_load_pdiffignore_lines(base_dir)
                   + _load_pdiffignore_lines(mod_dir))
    if progress is not None:
        progress(f"collecting base files: {base_dir}")
    base_files = collect_files(base_dir, excludes, root_ignore, progress, jobs)
    if progress is not None:
        progress(f"base: {len(base_files)} files; collecting modified files: {mod_dir}")
    mod_files = collect_files(mod_dir, excludes, root_ignore, progress, jobs)
    out = [HEADER]
    all_paths = sorted(set(base_files) | set(mod_files))
    if progress is not None:
        progress(f"modified: {len(mod_files)} files; diffing {len(all_paths)} paths...")

    def process_one(rel):
        lines = []
        bp = base_files.get(rel)
        mp = mod_files.get(rel)
        if bp and not mp:
            data = read_bytes(bp)
            csha = "" if is_binary(data) else f" csha256={canonical_segment_hash(read_lines(bp))}"
            lines.append(f"@deletefile {rel} sha256={sha256_hex(data)}{csha}")
            return lines
        if mp and not bp:
            data = read_bytes(mp)
            if is_binary(data):
                lines.append(f"@binary-new {rel} sha256={sha256_hex(data)}")
                return lines
            lines.append(f"@newfile {rel} lines={len(data.splitlines(True))}")
            for ln in data.splitlines(True):
                lines.append("+" + ln.decode("utf-8", "surrogateescape").rstrip("\n"))
                if not ln.endswith(b"\n"):
                    lines.append("\\ No newline at end of file")
            return lines
        a_data = read_bytes(bp)
        b_data = read_bytes(mp)
        if a_data == b_data:
            return lines
        if is_binary(a_data) or is_binary(b_data):
            lines.append(f"@binary {rel} old_sha256={sha256_hex(a_data)} new_sha256={sha256_hex(b_data)}")
            return lines
        a = a_data.splitlines(True)
        b = b_data.splitlines(True)
        lines.append(f"@file {rel}")
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            removed = a[i1:i2]
            added = b[j1:j2]
            prev = anchor_hash(a[i1 - 1]) if i1 > 0 else "START"
            nxt = anchor_hash(a[i2]) if i2 < len(a) else "EOF"
            cprev = canonical_anchor_hash(a[i1 - 1]) if i1 > 0 else "START"
            cnxt = canonical_anchor_hash(a[i2]) if i2 < len(a) else "EOF"
            hunk_line = (
                f"@hunk at={i1} del={len(removed)} sha256={segment_hash(removed)} "
                f"prev={prev} next={nxt} csha256={canonical_segment_hash(removed)} "
                f"cprev={cprev} cnext={cnxt}"
            )
            if prefix_chars > 0:
                if removed:
                    hint_src = removed[0][:prefix_chars]
                elif i2 < len(a):
                    hint_src = a[i2][:prefix_chars]
                else:
                    hint_src = b""
                if hint_src:
                    hunk_line += " hint=" + base64.b64encode(hint_src).decode("ascii")
            lines.append(hunk_line)
            for ln in added:
                lines.append("+" + ln.decode("utf-8", "surrogateescape").rstrip("\n"))
                if not ln.endswith(b"\n"):
                    lines.append("\\ No newline at end of file")
        return lines

    workers = _default_jobs(jobs)
    step = max(1, len(all_paths) // 20) if all_paths else 1
    if workers <= 1:
        for idx, rel in enumerate(all_paths):
            if progress is not None and idx % step == 0:
                progress(f"  diff {idx}/{len(all_paths)}: {rel}")
            out.extend(process_one(rel))
    else:
        results = {}
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(process_one, rel): rel for rel in all_paths}
            done_count = 0
            for fut in as_completed(futures):
                rel = futures[fut]
                results[rel] = fut.result()
                done_count += 1
                if progress is not None and done_count % step == 0:
                    progress(f"  diff {done_count}/{len(all_paths)}: {rel}")
        for rel in all_paths:
            out.extend(results[rel])
    out.append("@end")
    if progress is not None:
        progress(f"diff complete: {len(all_paths)} paths")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- parse

class Hunk:
    __slots__ = ("at", "delete", "sha", "prev", "next", "added", "csha", "cprev", "cnext", "hint")

    def __init__(self, at, delete, sha, prev, nxt, added, csha=None, cprev=None, cnext=None, hint=None):
        self.at = at
        self.delete = delete
        self.sha = sha
        self.prev = prev
        self.next = nxt
        self.added = added
        self.csha = csha
        self.cprev = cprev
        self.cnext = cnext
        self.hint = hint


def parse_patch(text):
    lines = text.split("\n")
    if not lines or lines[0].strip() != HEADER:
        raise PatchError(f"not a PrivateDiff patch (missing header '{HEADER}')")
    files = []  # list of (kind, path, payload)
    i = 1
    n = len(lines)
    while i < n:
        line = lines[i].rstrip("\r")
        if line.startswith("@end"):
            break
        if line.startswith("@deletefile "):
            parts = line.split()
            path = parts[1]
            sha = parts[2].split("=", 1)[1]
            csha = parts[3].split("=", 1)[1] if len(parts) > 3 and parts[3].startswith("csha256=") else None
            files.append(("deletefile", path, (sha, csha)))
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
                if i < n and lines[i].rstrip("\r").startswith("\\ No newline"):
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
            while i < n and lines[i].rstrip("\r").startswith("@hunk "):
                meta = dict(kv.split("=", 1) for kv in lines[i].split()[1:])
                i += 1
                added = []
                while i < n and lines[i].startswith("+"):
                    ln = lines[i][1:]
                    i += 1
                    if i < n and lines[i].rstrip("\r").startswith("\\ No newline"):
                        added.append(ln.encode("utf-8", "surrogateescape"))
                        i += 1
                    else:
                        added.append((ln + "\n").encode("utf-8", "surrogateescape"))
                hint = base64.b64decode(meta["hint"]) if "hint" in meta else None
                hunks.append(Hunk(int(meta["at"]), int(meta["del"]), meta["sha256"],
                                  meta["prev"], meta["next"], added,
                                  meta.get("csha256"), meta.get("cprev"), meta.get("cnext"),
                                  hint))
            files.append(("file", path, hunks))
            continue
        raise PatchError(f"line {i+1}: unrecognized patch line: {line[:80]!r}")
    return files


# ---------------------------------------------------------------- apply

def anchors_match(lines, idx, delete_count, prev, nxt, cprev, cnext, use_canonical):
    if use_canonical and cprev is not None:
        if cprev == "START":
            if idx != 0:
                return False
        elif idx == 0 or canonical_anchor_hash(lines[idx - 1]) != cprev:
            return False
        after = idx + delete_count
        if cnext == "EOF":
            if after != len(lines):
                return False
        elif after >= len(lines) or canonical_anchor_hash(lines[after]) != cnext:
            return False
        return True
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


def segment_matches(lines, idx, hunk, use_canonical):
    if use_canonical:
        if hunk.csha is None:
            return False
        return canonical_segment_hash(lines[idx:idx + hunk.delete]) == hunk.csha
    return segment_hash(lines[idx:idx + hunk.delete]) == hunk.sha


def match_at(lines, idx, hunk, use_canonical):
    if hunk.hint is not None:
        target = lines[idx] if idx < len(lines) else b""
        if target[:len(hunk.hint)] != hunk.hint:
            return False
    return (
        0 <= idx <= len(lines) - hunk.delete
        and segment_matches(lines, idx, hunk, use_canonical)
        and anchors_match(lines, idx, hunk.delete, hunk.prev, hunk.next,
                          hunk.cprev, hunk.cnext, use_canonical)
    )


def find_candidates(lines, hunk, use_canonical):
    cands = []
    if hunk.delete > 0:
        for idx in range(0, len(lines) - hunk.delete + 1):
            if match_at(lines, idx, hunk, use_canonical):
                cands.append(idx)
    else:
        for idx in range(0, len(lines) + 1):
            if match_at(lines, idx, hunk, use_canonical):
                cands.append(idx)
    return cands


def apply_patch(patch_text, target_dir, dry_run=False, progress=None, jobs=0,
                streaming=False):
    entries = parse_patch(patch_text)
    total = len(entries)
    if progress is not None:
        progress(f"{'checking' if dry_run else 'applying'} patch: {total} file(s) -> {target_dir}")
    workers = _default_jobs(jobs)
    paths = [path for _kind, path, _payload in entries]
    unique_paths = len(set(paths)) == len(paths)
    if not unique_paths:
        workers = 1  # duplicate paths: keep sequential entry order semantics
    # Streaming mode: write each file as soon as its entry validates,
    # instead of waiting for the whole patch. Faster on large patches,
    # but NOT atomic: if a later entry fails, earlier files stay written.
    use_streaming = bool(streaming) and not dry_run and unique_paths
    if progress is not None and streaming and not dry_run and not unique_paths:
        progress("streaming disabled: duplicate paths in patch (atomic mode)")
    if progress is not None and use_streaming:
        progress("streaming mode: writing each file as it validates (non-atomic on later failure)")

    def write_one(full, data):
        if data is None:
            os.remove(full)
        else:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)

    def compute_one(item):
        kind, path, payload = item
        if kind == "binary":
            raise PatchError(f"unsupported binary change in patch: {path}")
        full = os.path.join(target_dir, *path.split("/"))
        if kind == "deletefile":
            if not os.path.isfile(full):
                raise PatchError(f"{path}: file to delete not found")
            data = read_bytes(full)
            sha, csha = payload
            if sha256_hex(data) != sha and not (
                    csha and canonical_segment_hash(read_lines(full)) == csha):
                raise PatchError(f"{path}: deletefile hash mismatch")
            return full, None, f"delete {path}"
        if kind == "newfile":
            if os.path.exists(full):
                raise PatchError(f"{path}: newfile target already exists")
            return full, b"".join(payload), f"new {path} ({len(payload)} lines)"
        if not os.path.isfile(full):
            raise PatchError(f"{path}: file not found")
        lines = read_lines(full)
        hunks = sorted(payload, key=lambda h: h.at, reverse=True)
        relocated = 0
        canonical_used = 0
        for h in hunks:
            idx = None
            used_canonical = False
            if match_at(lines, h.at, h, False):
                idx = h.at
            elif match_at(lines, h.at, h, True):
                idx = h.at
                used_canonical = True
            else:
                cands = find_candidates(lines, h, False)
                if len(cands) != 1:
                    cands_c = find_candidates(lines, h, True)
                    if len(cands_c) == 1:
                        cands = cands_c
                        used_canonical = True
                if len(cands) != 1:
                    raise PatchError(
                        f"{path}: hunk at={h.at} del={h.delete} cannot be located "
                        f"uniquely (candidates={cands}); base tree differs from patch origin"
                    )
                idx = cands[0]
                relocated += 1
            if used_canonical:
                canonical_used += 1
            lines[idx:idx + h.delete] = h.added
        extra = []
        if relocated:
            extra.append(f"{relocated} relocated")
        if canonical_used:
            extra.append(f"{canonical_used} canonical")
        report_line = f"patch {path}: {len(hunks)} hunk(s)" + (f", {', '.join(extra)}" if extra else "")
        return full, b"".join(lines), report_line

    # Phase 1: compute and validate everything in memory (parallel per file).
    results = {}  # abspath -> bytes or None(delete)
    report = [None] * total
    step = max(1, total // 20) if total else 1
    if workers <= 1:
        for idx, item in enumerate(entries):
            if progress is not None and idx % step == 0:
                progress(f"  {idx}/{total}: {item[1]}")
            full, data, line = compute_one(item)
            if use_streaming:
                write_one(full, data)
            else:
                results[full] = data
            report[idx] = line
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(compute_one, item): idx for idx, item in enumerate(entries)}
            done_count = 0
            for fut in as_completed(futures):
                idx = futures[fut]
                full, data, line = fut.result()
                if use_streaming:
                    write_one(full, data)
                else:
                    results[full] = data
                report[idx] = line
                done_count += 1
                if progress is not None and done_count % step == 0:
                    progress(f"  {done_count}/{total}: {entries[idx][1]}")
    # Phase 2: write (skipped in streaming mode: files were written as
    # each entry validated).
    if not dry_run and not use_streaming:
        if progress is not None:
            progress(f"validation OK; writing {len(results)} file(s)...")
        for full, data in results.items():
            write_one(full, data)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="privatediff", description="Hash-based private patch tool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("diff", help="create a .pdiff from base and modified trees")
    d.add_argument("base")
    d.add_argument("modified")
    d.add_argument("-o", "--output", default=None)
    d.add_argument("--prefix-chars", type=int, default=0,
                   help="also embed the first N characters of each hunk's first "
                        "removed/anchor line (base64 hint= field); off by default")
    d.add_argument("--exclude", action="append", default=[],
                   help="path pattern to skip in both trees (repeatable)")
    d.add_argument("--progress", action="store_true",
                   help="show progress (default; kept for compatibility)")
    d.add_argument("-q", "--quiet", action="store_true",
                   help="suppress progress output (also: PRIVATEDIFF_PROGRESS=0)")
    d.add_argument("-j", "--jobs", type=int, default=0,
                   help="worker threads for scanning/diffing (0=auto, or PRIVATEDIFF_JOBS)")
    for name in ("apply", "check"):
        p = sub.add_parser(name, help=f"{name} a .pdiff to a tree")
        p.add_argument("patch")
        p.add_argument("target")
        p.add_argument("--progress", action="store_true",
                       help="show progress (default; kept for compatibility)")
        p.add_argument("-q", "--quiet", action="store_true",
                       help="suppress progress output (also: PRIVATEDIFF_PROGRESS=0)")
        p.add_argument("-j", "--jobs", type=int, default=0,
                       help="worker threads for applying files (0=auto, or PRIVATEDIFF_JOBS)")
        p.add_argument("--streaming", action="store_true",
                       help="apply only: write each file as soon as it validates "
                            "(faster, but non-atomic if a later file fails)")
    args = ap.parse_args(argv)

    if args.cmd == "diff":
        quiet = args.quiet or os.environ.get("PRIVATEDIFF_PROGRESS") == "0"
        if args.progress:
            quiet = False
        progress = None if quiet else (lambda m: print(m, file=sys.stderr, flush=True))
        text = make_diff(args.base, args.modified, prefix_chars=args.prefix_chars,
                         excludes=args.exclude, progress=progress, jobs=args.jobs)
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
    quiet_ac = getattr(args, "quiet", False) or os.environ.get("PRIVATEDIFF_PROGRESS") == "0"
    if getattr(args, "progress", False):
        quiet_ac = False
    progress_ac = None if quiet_ac else (lambda m: print(m, file=sys.stderr, flush=True))
    try:
        report = apply_patch(text, args.target, dry_run=dry,
                             progress=progress_ac, jobs=getattr(args, "jobs", 0),
                             streaming=getattr(args, "streaming", False))
    except PatchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for line in report:
        print(line)
    print(("CHECK OK" if dry else "APPLIED OK") + f" ({len(report)} file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
