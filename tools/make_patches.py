#!/usr/bin/env python3
"""Generate the two patch artifacts for a finished round of changes.

Outputs:
  * a .pdiff (hash-based PrivateDiff format) - safe to upload/share, it
    contains no removed/context lines from the base tree
  * optionally, a normal unified git diff - LOCAL ONLY, for development
    convenience; never commit or publish it (it contains base-code text)

Usage:
  python tools/make_patches.py --base BASE_DIR --modified MOD_DIR \
      --out-pdiff changes.pdiff --git-repo ENGINE_REPO \
      --local-patch changes_local.patch [--prefix-chars 8]
"""
import argparse
import hashlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import privatediff


def make_patches(base, modified, out_pdiff, prefix_chars=0,
                 git_repo=None, local_patch=None, excludes=(),
                 progress=None, quiet=False, jobs=0):
    """Create the shareable .pdiff and, optionally, the local git diff.

    Progress is printed to stderr by default; pass quiet=True (or set
    PRIVATEDIFF_PROGRESS=0) to silence it. progress=False also silences.
    """
    enabled = True if progress is None else bool(progress)
    if quiet or os.environ.get("PRIVATEDIFF_PROGRESS") == "0":
        enabled = False
    cb = (lambda m: print(m, file=sys.stderr, flush=True)) if enabled else None
    text = privatediff.make_diff(base, modified, prefix_chars=prefix_chars,
                                 excludes=excludes, progress=cb, jobs=jobs)
    with open(out_pdiff, "w", encoding="utf-8", errors="surrogateescape",
              newline="\n") as f:
        f.write(text)
    data = open(out_pdiff, "rb").read()
    result = {
        "pdiff": out_pdiff,
        "pdiff_sha256": hashlib.sha256(data).hexdigest(),
        "local_patch": None,
    }
    if git_repo:
        if not local_patch:
            raise ValueError("--local-patch is required with --git-repo")
        diff = subprocess.run(
            ["git", "-C", git_repo, "diff", "--binary"],
            check=True, stdout=subprocess.PIPE).stdout
        with open(local_patch, "wb") as f:
            f.write(diff)
        result["local_patch"] = local_patch
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Create a shareable .pdiff plus a local-only git diff")
    ap.add_argument("--base", required=True, help="pristine base tree")
    ap.add_argument("--modified", required=True, help="modified tree")
    ap.add_argument("--out-pdiff", required=True, help=".pdiff output path")
    ap.add_argument("--prefix-chars", type=int, default=0,
                    help="embed first-N-chars hints in the .pdiff (default 0)")
    ap.add_argument("--git-repo", default=None,
                    help="git repo whose working diff becomes the local patch")
    ap.add_argument("--local-patch", default=None,
                    help="local-only normal diff output path (never publish)")
    ap.add_argument("--exclude", action="append", default=[],
                    help="path pattern to skip in both trees (repeatable)")
    ap.add_argument("--progress", action="store_true",
                    help="show progress (default; kept for compatibility)")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="suppress progress output (also: PRIVATEDIFF_PROGRESS=0)")
    ap.add_argument("-j", "--jobs", type=int, default=0,
                    help="worker threads for scanning/diffing (0=auto, or PRIVATEDIFF_JOBS)")
    args = ap.parse_args(argv)

    result = make_patches(
        args.base, args.modified, args.out_pdiff,
        prefix_chars=args.prefix_chars,
        git_repo=args.git_repo, local_patch=args.local_patch,
        excludes=args.exclude,
        progress=True if args.progress else None, quiet=args.quiet,
        jobs=args.jobs)
    print(f"pdiff: {result['pdiff']}")
    print(f"pdiff sha256: {result['pdiff_sha256']}")
    if result["local_patch"]:
        print(f"local patch (DO NOT PUBLISH): {result['local_patch']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
