#!/usr/bin/env python3
"""Extract release notes for a given version tag from CHANGELOG.md.

Strictly uses the Python standard library so it can run in any CI environment.
Exits with code 0 when a non-empty matching section is found, or code 1 when
no matching section exists (allowing workflows to fall back to generated notes).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_HEADING_RE = re.compile(r"^##\s+(.*)$")


def normalize_version(tag: str) -> str:
    """Strip a leading 'v'/'V' and surrounding whitespace from a version tag."""
    cleaned = tag.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    if not cleaned:
        raise ValueError("Tag/version must not be empty")
    return cleaned


def _heading_matches_version(heading_body: str, version: str) -> bool:
    """Return True if a level-2 Markdown heading targets ``version`` exactly."""
    pattern = re.compile(
        rf"^(?:\[v?{re.escape(version)}\]|v?{re.escape(version)})(?:\s|$|[-—–(:])",
        re.IGNORECASE,
    )
    return pattern.match(heading_body.strip()) is not None


def extract_release_notes(changelog_text: str, tag: str) -> str | None:
    """Return the Markdown body under the matching ``##`` version heading, or None."""
    version = normalize_version(tag)
    lines = changelog_text.splitlines()

    start_idx: int | None = None
    for idx, line in enumerate(lines):
        m = _HEADING_RE.match(line)
        if m and _heading_matches_version(m.group(1), version):
            start_idx = idx + 1
            break

    if start_idx is None:
        return None

    collected: list[str] = []
    for line in lines[start_idx:]:
        if _HEADING_RE.match(line):
            break
        collected.append(line)

    body = "\n".join(collected).strip()
    if not body:
        return None
    return body + "\n"


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass

    parser = argparse.ArgumentParser(
        description="Extract release notes for a version tag from CHANGELOG.md."
    )
    parser.add_argument("--tag", required=True, help="Release tag or version (e.g. v0.1.1)")
    parser.add_argument(
        "--changelog",
        default="CHANGELOG.md",
        help="Path to CHANGELOG.md (default: CHANGELOG.md)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional file path to write extracted Markdown notes",
    )
    args = parser.parse_args(argv)

    changelog_path = Path(args.changelog)
    if not changelog_path.is_file():
        print(f"Changelog not found: {changelog_path}", file=sys.stderr)
        return 1

    try:
        notes = extract_release_notes(changelog_path.read_text(encoding="utf-8"), args.tag)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if not notes:
        if args.output:
            out_path = Path(args.output)
            if out_path.exists():
                out_path.unlink()
        print(f"No CHANGELOG.md section found for tag {args.tag}", file=sys.stderr)
        return 1

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(notes, encoding="utf-8")
    else:
        sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
