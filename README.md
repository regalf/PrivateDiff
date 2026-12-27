# PrivateDiff

Tool (Python, standard library only) to create and apply patches in a
proprietary format designed to share **only our own changes**, without
including base-code text in the patch file.

## Why this tool exists, and its scope

This tool exists for one project: **SourceReforged**
(https://github.com/regalf/SourceReforged). There, patches against a
proprietary codebase must be published and applied **without showing any
snippet of the proprietary base code** — a normal unified diff would leak
the removed/context lines in plain text, while a `.pdiff` only identifies
them by hash and carries our own added lines. PrivateDiff is the piece
that creates and applies those patches.

Scope, honestly stated:

- PrivateDiff is **not intended for use outside the SourceReforged
  project**. It is not a general-purpose patch tool for other codebases.
- The script, its command line, and even the `.pdiff` format **will
  change and evolve** as SourceReforged's needs evolve. Breaking changes
  between rounds are possible; compatibility is pursued for the
  SourceReforged patch collection, not promised for external users.

## Why a format different from unified diff

A normal `.patch` contains, in plain text:

- the lines **removed** from the base (original text, line by line)
- 3 lines of **context** around each change (with `-U0` the context
  disappears, but the removed lines remain)

PrivateDiff instead contains only:

- relative file paths and line numbers/how many lines are removed
- **SHA-256 hashes** of the removed segment and of the neighbouring
  anchor lines (previous / next line) — no original line is ever written
- the **added lines**, which are our code

Whoever receives the patch must already have the base tree: the hashes
verify that the base matches the one the patch was generated against,
and **relocate** hunks if line numbers have drifted, without needing
textual context.

Honest limitations of the format:

- a hash of a short, predictable line is in principle dictionary-
  attackable: the format avoids *reproducing* the text, it is not
  encryption
- `--prefix-chars N` (default 0, off) adds, per hunk, the first N
  characters of the first removed/anchor line in `hint` (base64, which
  is an encoding not an encryption): it does not increase the hash
  strength, it makes the patch readable at a glance before applying it
  while exposing those few characters per hunk. For maximum privacy: 0
- binary files are not supported (the patch marks them and application
  fails explicitly instead of corrupting data)
- the patch alone grants no rights over the base code: you need a
  legitimate copy of the starting tree

## Format (`*.pdiff`)

```text
PRIVATEDIFF/1 sha256
@file path/relative.cpp
@hunk at=<0-based index> del=<n> sha256=<removed segment hash> prev=<previous line hash|START> next=<next line hash|EOF> csha256=<canonical hash> cprev=<...> cnext=<...> [hint=<base64 first N chars>]
+<added line>
@newfile path/new.h lines=<n>
+<added line>
@deletefile path/old.cpp sha256=<whole-file hash>
@binary path old_sha256=<...> new_sha256=<...>   (not applicable: explicit error)
@end
```

Added lines without a trailing newline are followed by the marker line
`\ No newline at end of file` (as in unified diffs).

## Usage

```bash
# create a patch by comparing two trees (base -> modified)
python privatediff.py diff <base_dir> <modified_dir> -o changes.pdiff
# optional: readable preview of the first N characters of the touched line per hunk
python privatediff.py diff <base_dir> <modified_dir> -o changes.pdiff --prefix-chars 8

# progress is printed to stderr by default while scanning/diffing large
# trees; silence it with --quiet (or PRIVATEDIFF_PROGRESS=0).
# tools/make_patches.py accepts the same flags.
python privatediff.py diff <base_dir> <modified_dir> -o changes.pdiff --quiet

# scanning and per-file diffing (and patch application) run on a thread
# pool; tune it with -j/--jobs (0 = auto, up to 8; or PRIVATEDIFF_JOBS).
# Output is identical regardless of the worker count.
python privatediff.py diff <base_dir> <modified_dir> -o changes.pdiff -j 4
python privatediff.py apply changes.pdiff <target_dir> -j 4

# verify without writing anything
python privatediff.py check changes.pdiff <target_dir>

# apply (atomic on writes: if a hunk fails to apply, nothing is written)
python privatediff.py apply changes.pdiff <target_dir>
```

Application first tries the exact position; if the hash does not match
it searches for the single point in the file where the segment (or the
anchor pair, for pure insertions) matches. Zero or more than one
candidate = error and no writes.

## Ignoring files: `.pdiffignore`

When generating a patch (`diff`, or `tools/make_patches.py`), the trees are
filtered through any `.pdiffignore` files they contain — same idea as
`.gitignore`: one pattern per line, `#` comments, `!` negation, patterns
without a slash match by file name at any depth, patterns with a slash are
anchored to the directory containing the `.pdiffignore`, a trailing `/`
matches directories only, and `*`/`**` wildcards work as in fnmatch.
Ignore files may live in subdirectories and apply to their subtree (deeper
files win). Root-level rules from either tree apply to both sides, so a
file ignored on only one side never appears as added/deleted. The
`.pdiffignore` files themselves are never part of a patch, and neither are
VCS metadata (`.git` — including the `.git` *file* created by
`git worktree`), `.svn`, or `__pycache__`.

Example `.pdiffignore` (repo root):

```gitignore
# build output and scratch trees
compilati/
**/build2022/
src_main/lib/public/Release/
*.log
!keep.log
PLAN.md
```

Explicit `--exclude` patterns still work and are combined with
`.pdiffignore` rules.

## Tests

```bash
python -m unittest discover -s tests -v
```

The tests use synthetic files only: they verify diff→apply round-trips,
absence of base sentinels from the patch text, relocation with lines
inserted before, tamper detection with atomicity, and new/delete files.

## Project conventions

- All code comments, this README, and every Markdown document in our
  projects are written in **English**, to keep the projects
  internationally readable.
- At the end of a round of changes, two artifacts are produced:
  1. a **normal git diff published nowhere** — it stays on the local
     machine only (`*.patch` is git-ignored in our repos), because it
     contains removed/context lines of the base code;
  2. a **`.pdiff`** generated with `tools/make_patches.py` — hashes and
     our added lines only — which is the artifact that may be uploaded
     (to the public SourceReforged repository) and shared.

```bash
python tools/make_patches.py --base <pristine> --modified <worktree> \
    --out-pdiff changes.pdiff --git-repo <engine-repo> \
    --local-patch changes_local.patch
# then verify the shareable artifact against a pristine copy:
python privatediff.py check changes.pdiff <pristine-copy>
```

## License

Our tool, MIT (see `LICENSE`). The sources the patches operate on remain
under their respective licenses.
