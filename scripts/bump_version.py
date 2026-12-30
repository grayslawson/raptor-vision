#!/usr/bin/env python3
"""Unified PEP 440 version calculation and synchronization for raptor-optics.

``pyproject.toml`` (``[project].version``) is the single source of truth. This
script computes the next release or nightly version (strictly PEP 440 ordered)
and atomically updates version declarations across the repository.

Examples:
    python scripts/bump_version.py next-nightly
    python scripts/bump_version.py next-nightly --date 20261230
    python scripts/bump_version.py next-release --from-commits
    python scripts/bump_version.py set 0.4.2 --dry-run
    python scripts/bump_version.py set 0.4.2.dev20261230 --pyproject-only
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

PEP440_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:(?P<pre_label>a|b|rc)(?P<pre_num>\d+))?"
    r"(?:\.dev(?P<dev_num>\d+))?$"
)

CONVENTIONAL_RE = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$"
)

RELEASE_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$")

PROJECT_SECTION_RE = re.compile(r"(?ms)^\[project\]\s*\n.*?(?=^\[|\Z)")
PROJECT_VERSION_RE = re.compile(r'(?m)^(version\s*=\s*")([^"]+)(")$')

BADGE_VERSION_RE = re.compile(
    r"(version-)(\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.dev\d+)?)(-)"
)
GIT_REF_RE = re.compile(
    r"((?:raptor-optics|raptor-vision)@v)(\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.dev\d+)?)\b"
)

_PRE_ORDER = {"a": 1, "b": 2, "rc": 3, None: 4}


@dataclass(frozen=True)
class ParsedVersion:
    major: int
    minor: int
    patch: int
    pre_label: str | None = None
    pre_num: int | None = None
    dev_num: int | None = None

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.pre_label is not None and self.pre_num is not None:
            base = f"{base}{self.pre_label}{self.pre_num}"
        if self.dev_num is not None:
            base = f"{base}.dev{self.dev_num}"
        return base

    def sort_key(self) -> tuple[int, int, int, int, int, int, int]:
        """Return a total-order key matching PEP 440 ordering."""
        pre_rank = _PRE_ORDER[self.pre_label]
        pre_n = self.pre_num if self.pre_num is not None else 0
        # Non-dev releases sort after dev releases with the same base+pre.
        is_non_dev = 1 if self.dev_num is None else 0
        dev_n = self.dev_num if self.dev_num is not None else 0
        return (self.major, self.minor, self.patch, pre_rank, pre_n, is_non_dev, dev_n)


def parse_version(raw: str) -> ParsedVersion:
    text = raw.strip()
    if text.startswith("v"):
        text = text[1:]
    match = PEP440_RE.fullmatch(text)
    if not match:
        raise ValueError(
            f"Invalid PEP 440 version {raw!r}; expected MAJOR.MINOR.PATCH[aN|bN|rcN][.devM]"
        )
    pre_label = match.group("pre_label")
    pre_num = int(match.group("pre_num")) if match.group("pre_num") is not None else None
    dev_num = int(match.group("dev_num")) if match.group("dev_num") is not None else None
    return ParsedVersion(
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
        pre_label=pre_label,
        pre_num=pre_num,
        dev_num=dev_num,
    )


def next_nightly(raw: str, date_str: str | None = None) -> str:
    """Compute a PEP 440 nightly version strictly greater than ``raw``.

    - ``0.4.1`` -> ``0.4.2.devYYYYMMDD`` (sorts after 0.4.1, before 0.4.2)
    - ``0.5.0b1`` -> ``0.5.0b2.devYYYYMMDD`` (sorts after 0.5.0b1, before 0.5.0b2)
    - ``0.5.0b2.dev20261229`` -> ``0.5.0b2.dev20261230``
    """
    ver = parse_version(raw)
    stamp = date_str or dt.datetime.now(dt.UTC).strftime("%Y%m%d")
    if not re.fullmatch(r"\d{8,14}", stamp):
        raise ValueError(f"Nightly date stamp must be 8-14 digits (YYYYMMDD[HHMMSS]), got {stamp!r}")
    dev_num = int(stamp)

    if ver.dev_num is not None:
        return str(
            ParsedVersion(ver.major, ver.minor, ver.patch, ver.pre_label, ver.pre_num, dev_num)
        )
    if ver.pre_label is not None and ver.pre_num is not None:
        return str(
            ParsedVersion(ver.major, ver.minor, ver.patch, ver.pre_label, ver.pre_num + 1, dev_num)
        )
    return str(ParsedVersion(ver.major, ver.minor, ver.patch + 1, dev_num=dev_num))


def classify_commits(messages: list[str]) -> str:
    """Classify Conventional Commit messages into major/minor/patch/none.

    Mirrors ``cliff.toml``:
    - Breaking (``!`` or ``BREAKING CHANGE:``/``BREAKING-CHANGE:``) -> ``major``
    - ``feat`` -> ``minor``
    - ``fix``, ``perf``, ``sec``, ``security``, ``packaging``, or non-deps ``build`` -> ``patch``
    - ``chore``, ``ci``, ``test``, ``style``, ``refactor``, ``docs``, ``build(deps...)`` -> ``none``
    """
    impact = "none"
    rank = {"none": 0, "patch": 1, "minor": 2, "major": 3}

    for msg in messages:
        lines = [line.strip() for line in msg.splitlines() if line.strip()]
        if not lines:
            continue
        subject = lines[0]
        body = "\n".join(lines[1:])

        if re.search(r"^(BREAKING CHANGE|BREAKING-CHANGE):", body, re.MULTILINE):
            return "major"

        match = CONVENTIONAL_RE.match(subject)
        if not match:
            continue
        ctype = match.group("type")
        scope = match.group("scope") or ""
        bang = bool(match.group("bang"))

        if bang:
            return "major"

        if ctype == "build" and scope.startswith("deps"):
            continue

        candidate = "none"
        if ctype == "feat":
            candidate = "minor"
        elif ctype in {"fix", "perf", "sec", "security", "packaging", "build"}:
            candidate = "patch"

        if rank[candidate] > rank[impact]:
            impact = candidate

    return impact


def next_release(raw: str, bump: str, *, channel: str = "auto") -> str:
    """Compute the next release version from ``raw`` and a bump kind.

    ``channel`` controls pre-release behavior:
    - ``auto`` (default): if ``raw`` is a pre-release, keep advancing that
      pre-release series (e.g. ``0.5.0b1`` -> ``0.5.0b2``) unless ``bump``
      explicitly asks for ``alpha``, ``beta``, ``rc``, or ``final``.
    - ``stable``: always emit a final ``MAJOR.MINOR.PATCH`` version.
    """
    ver = parse_version(raw)
    if bump == "none":
        raise ValueError("No releasable commits found")

    if bump == "final":
        return str(ParsedVersion(ver.major, ver.minor, ver.patch))

    if bump in {"alpha", "beta", "rc"}:
        label = {"alpha": "a", "beta": "b", "rc": "rc"}[bump]
        if ver.pre_label == label and ver.pre_num is not None:
            return str(ParsedVersion(ver.major, ver.minor, ver.patch, label, ver.pre_num + 1))
        if ver.pre_label is not None and _PRE_ORDER[label] > _PRE_ORDER[ver.pre_label]:
            return str(ParsedVersion(ver.major, ver.minor, ver.patch, label, 1))
        return str(ParsedVersion(ver.major, ver.minor, ver.patch + 1, label, 1))

    if channel == "auto" and ver.pre_label is not None and ver.pre_num is not None:
        return str(ParsedVersion(ver.major, ver.minor, ver.patch, ver.pre_label, ver.pre_num + 1))

    if bump == "major":
        if ver.major == 0 and channel != "stable":
            return str(ParsedVersion(0, ver.minor + 1, 0))
        return str(ParsedVersion(ver.major + 1, 0, 0))
    if bump == "minor":
        return str(ParsedVersion(ver.major, ver.minor + 1, 0))
    if bump == "patch":
        if ver.pre_label is not None:
            return str(ParsedVersion(ver.major, ver.minor, ver.patch))
        return str(ParsedVersion(ver.major, ver.minor, ver.patch + 1))
    raise ValueError(f"Unsupported bump kind: {bump!r}")


def _read_repo_version(root: Path) -> str:
    pyproject = root / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version.strip():
        raise RuntimeError(f"Missing [project].version in {pyproject}")
    return version.strip()


def _replace_project_version(text: str, new_version: str) -> str:
    section_match = PROJECT_SECTION_RE.search(text)
    if not section_match:
        raise RuntimeError("Expected [project] table not found in pyproject.toml")
    section = section_match.group(0)
    if not PROJECT_VERSION_RE.search(section):
        raise RuntimeError("Expected version declaration not found in [project] table of pyproject.toml")
    updated_section = PROJECT_VERSION_RE.sub(rf"\g<1>{new_version}\g<3>", section, count=1)
    return text[: section_match.start()] + updated_section + text[section_match.end() :]


def _atomic_write(path: Path, content: str) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _git_commits_since_last_tag(root: Path) -> tuple[str | None, list[str]]:
    tags_proc = subprocess.run(
        ["git", "tag", "--sort=-creatordate"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    last_tag = next(
        (t.strip() for t in tags_proc.stdout.splitlines() if RELEASE_TAG_RE.fullmatch(t.strip())),
        None,
    )
    rev_range = f"{last_tag}..HEAD" if last_tag else "HEAD"
    log_proc = subprocess.run(
        ["git", "log", rev_range, "--format=%B%x1e"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    messages = [chunk.strip() for chunk in log_proc.stdout.split("\x1e") if chunk.strip()]
    return last_tag, messages


def apply_version(
    root: Path,
    new_version: str,
    *,
    dry_run: bool = False,
    pyproject_only: bool = False,
) -> list[str]:
    """Update ``pyproject.toml`` and synced version references atomically.

    All replacements are validated and staged in memory before any file is
    written, so a pattern mismatch never leaves the repository half-updated.
    """
    parsed = parse_version(new_version)
    canonical = str(parsed)
    old_version = _read_repo_version(root)

    staged: list[tuple[str, str]] = []

    pyproject_path = root / "pyproject.toml"
    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    updated_pyproject = _replace_project_version(pyproject_text, canonical)
    if updated_pyproject != pyproject_text:
        staged.append(("pyproject.toml", updated_pyproject))

    if not pyproject_only:
        candidates: list[str] = ["README.md"]
        docs_dir = root / "docs"
        if docs_dir.is_dir():
            candidates.extend(str(p.relative_to(root).as_posix()) for p in sorted(docs_dir.rglob("*.md")))

        seen: set[str] = set()
        for rel in candidates:
            if rel in seen:
                continue
            seen.add(rel)
            path = root / rel
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")

            def _replace_badge(match: re.Match[str], _old: str = old_version) -> str:
                if match.group(2) == _old:
                    return f"{match.group(1)}{canonical}{match.group(3)}"
                return match.group(0)

            def _replace_ref(match: re.Match[str], _old: str = old_version) -> str:
                if match.group(2) == _old:
                    return f"{match.group(1)}{canonical}"
                return match.group(0)

            updated = text
            if rel == "README.md":
                updated = BADGE_VERSION_RE.sub(_replace_badge, updated)
            updated = GIT_REF_RE.sub(_replace_ref, updated)
            if updated != text:
                staged.append((rel, updated))

    if not dry_run:
        for rel, new_text in staged:
            _atomic_write(root / rel, new_text)

    return [rel for rel, _ in staged]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="raptor-optics version calculation and sync tool")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root containing pyproject.toml (default: parent of scripts/)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_nightly = sub.add_parser("next-nightly", help="Print the next PEP 440 nightly version")
    p_nightly.add_argument("--from-version", help="Override current pyproject.toml version")
    p_nightly.add_argument("--date", help="Date stamp YYYYMMDD[HHMMSS] (default: current UTC date)")

    p_rel = sub.add_parser("next-release", help="Compute the next release version")
    p_rel.add_argument("--from-version", help="Override current pyproject.toml version")
    p_rel.add_argument(
        "--from-commits",
        action="store_true",
        help="Infer bump level from Conventional Commits since the last v* tag",
    )
    p_rel.add_argument(
        "--bump",
        choices=["major", "minor", "patch", "alpha", "beta", "rc", "final"],
        help="Explicit bump kind",
    )
    p_rel.add_argument(
        "--channel",
        choices=["auto", "stable"],
        default="auto",
        help="auto keeps advancing pre-releases; stable emits MAJOR.MINOR.PATCH",
    )

    p_set = sub.add_parser("set", help="Synchronize pyproject.toml and versioned refs to a version")
    p_set.add_argument("version", help="Target PEP 440 version")
    p_set.add_argument("--dry-run", action="store_true", help="Print files that would change")
    p_set.add_argument(
        "--pyproject-only",
        action="store_true",
        help="Update only pyproject.toml (used for ephemeral nightly builds)",
    )

    args = parser.parse_args(argv)
    root: Path = args.root.resolve()

    if args.command == "next-nightly":
        base = args.from_version or _read_repo_version(root)
        print(next_nightly(base, args.date))
        return 0

    if args.command == "next-release":
        base = args.from_version or _read_repo_version(root)
        if args.from_commits:
            _, messages = _git_commits_since_last_tag(root)
            impact = classify_commits(messages)
            if impact == "none":
                return 0
            print(next_release(base, impact, channel=args.channel))
            return 0
        if not args.bump:
            parser.error("next-release requires --from-commits or --bump")
        print(next_release(base, args.bump, channel=args.channel))
        return 0

    if args.command == "set":
        changed = apply_version(
            root,
            args.version,
            dry_run=args.dry_run,
            pyproject_only=args.pyproject_only,
        )
        if not changed:
            print(f"Already at {args.version}")
        else:
            verb = "Would update" if args.dry_run else "Updated"
            print(f"{verb} {len(changed)} file(s) to {args.version}:")
            for rel in changed:
                print(f"  {rel}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
