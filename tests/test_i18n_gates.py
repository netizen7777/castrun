"""Cross-stack i18n symmetry, placeholder integrity, and raw-CJK regression gates."""

from __future__ import annotations

import json
import re
import shutil
import string
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
I18NEXT_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
SIMPLE_BRACE_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NLS_REF_RE = re.compile(r"%([A-Za-z0-9_.-]+)%")

JSON_CATALOG_SPECS = [
    pytest.param(
        "castrun-core",
        REPO_ROOT / "castrun" / "locales" / "en.json",
        REPO_ROOT / "castrun" / "locales" / "zh-CN.json",
        "python",
        id="castrun-locales",
    ),
    pytest.param(
        "ui-webview",
        REPO_ROOT / "ui" / "src" / "i18n" / "locales" / "en.json",
        REPO_ROOT / "ui" / "src" / "i18n" / "locales" / "zh-CN.json",
        "i18next",
        id="ui-locales",
    ),
    pytest.param(
        "ide-package-nls",
        REPO_ROOT / "ide-extension" / "package.nls.json",
        REPO_ROOT / "ide-extension" / "package.nls.zh-cn.json",
        "simple",
        id="ide-package-nls",
    ),
    pytest.param(
        "ide-extension",
        REPO_ROOT / "ide-extension" / "src" / "i18n" / "locales" / "en.json",
        REPO_ROOT / "ide-extension" / "src" / "i18n" / "locales" / "zh-CN.json",
        "simple",
        id="ide-extension-locales",
    ),
]

CJK_SCAN_ROOTS = (
    REPO_ROOT / "ui" / "src",
    REPO_ROOT / "overlay",
    REPO_ROOT / "ide-extension" / "src",
)

# Inline dictionaries & builtin role alias lookup tables explicitly allowed to contain CJK.
ALLOWED_INLINE_OBJECTS: dict[str, tuple[str, ...]] = {
    "overlay/capsule-state.mjs": ("CAPSULE_MESSAGES", "BUILTIN_ROLE_ALIASES"),
    "overlay/capsule-inject.mjs": ("CAPSULE_MESSAGES", "BUILTIN_ROLE_ALIASES"),
    "ui/src/i18n/index.ts": ("BUILTIN_ROLE_DEFAULT_LABELS",),
}


def _flatten_catalog(data: Any, prefix: str = "") -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AssertionError(f"Expected dict at {prefix or '<root>'}, got {type(data).__name__}")
    out: dict[str, Any] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not key:
            raise AssertionError(f"Invalid catalog key {key!r} under {prefix or '<root>'}")
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            if not value:
                raise AssertionError(f"Empty nested object at key {full_key!r}")
            out.update(_flatten_catalog(value, full_key))
        else:
            out[full_key] = value
    return out


def _extract_placeholders(text: str, style: str) -> tuple[set[str], str | None]:
    """Return (placeholder_names, syntax_error_or_None)."""
    if style == "i18next":
        names = set(I18NEXT_PLACEHOLDER_RE.findall(text))
        remainder = I18NEXT_PLACEHOLDER_RE.sub("", text)
        if "{" in remainder or "}" in remainder:
            return names, f"unclosed or malformed brace in i18next template: {text!r}"
        return names, None

    if style == "python":
        formatter = string.Formatter()
        names: set[str] = set()
        try:
            for _, field_name, format_spec, _ in formatter.parse(text):
                if field_name is not None:
                    if not field_name.strip():
                        return names, f"empty placeholder '{{}}' in template: {text!r}"
                    names.add(field_name)
                if format_spec:
                    for _, nested_field, _, _ in formatter.parse(format_spec):
                        if nested_field is not None:
                            names.add(nested_field)
        except ValueError as exc:
            return names, f"malformed Python format brace ({exc}): {text!r}"
        return names, None

    if style == "simple":
        names = set(SIMPLE_BRACE_PLACEHOLDER_RE.findall(text))
        remainder = SIMPLE_BRACE_PLACEHOLDER_RE.sub("", text)
        if "{" in remainder or "}" in remainder:
            return names, f"unclosed or malformed brace in template: {text!r}"
        return names, None

    raise ValueError(f"Unsupported placeholder style: {style!r}")


def _assert_catalog_pair_symmetry(
    label: str,
    en_raw: dict[str, Any],
    zh_raw: dict[str, Any],
    style: str,
) -> None:
    en_flat = _flatten_catalog(en_raw)
    zh_flat = _flatten_catalog(zh_raw)

    assert en_flat, f"[{label}] en catalog must not be empty"
    assert zh_flat, f"[{label}] zh-CN catalog must not be empty"

    en_keys = set(en_flat.keys())
    zh_keys = set(zh_flat.keys())
    only_en = sorted(en_keys - zh_keys)
    only_zh = sorted(zh_keys - en_keys)
    assert not only_en and not only_zh, (
        f"[{label}] key mismatch: only_in_en={only_en}, only_in_zh={only_zh}"
    )

    errors: list[str] = []
    for key in sorted(en_keys):
        en_val = en_flat[key]
        zh_val = zh_flat[key]

        if not isinstance(en_val, str) or not en_val.strip():
            errors.append(f"{key}: en value must be a non-empty string, got {en_val!r}")
            continue
        if not isinstance(zh_val, str) or not zh_val.strip():
            errors.append(f"{key}: zh-CN value must be a non-empty string, got {zh_val!r}")
            continue

        en_ph, en_err = _extract_placeholders(en_val, style)
        zh_ph, zh_err = _extract_placeholders(zh_val, style)
        if en_err:
            errors.append(f"{key} [en]: {en_err}")
        if zh_err:
            errors.append(f"{key} [zh-CN]: {zh_err}")
        if not en_err and not zh_err and en_ph != zh_ph:
            errors.append(
                f"{key}: placeholder mismatch en={sorted(en_ph)} vs zh-CN={sorted(zh_ph)}"
            )

    assert not errors, f"[{label}] catalog validation failed:\n" + "\n".join(errors)


def _load_overlay_capsule_messages() -> dict[str, dict[str, str]]:
    state_path = REPO_ROOT / "overlay" / "capsule-state.mjs"
    node_bin = shutil.which("node")
    if node_bin:
        script = (
            "import { pathToFileURL } from 'node:url';"
            "const mod = await import(pathToFileURL(process.argv[1]).href);"
            "process.stdout.write(JSON.stringify(mod.CAPSULE_MESSAGES));"
        )
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", script, str(state_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        loaded = json.loads(proc.stdout)
        assert isinstance(loaded, dict)
        return loaded

    # Pure-Python fallback when Node.js is not installed on the test host.
    source = state_path.read_text(encoding="utf-8")
    span = _find_const_declaration_span(source, "CAPSULE_MESSAGES")
    assert span is not None, "CAPSULE_MESSAGES not found in overlay/capsule-state.mjs"
    block = source[span[0] : span[1]]
    result: dict[str, dict[str, str]] = {}
    for locale_key in ("zh-CN", "en"):
        loc_match = re.search(
            rf"(?:['\"]{re.escape(locale_key)}['\"]|\b{re.escape(locale_key)}\b)\s*:\s*(?:Object\.freeze\s*\(\s*)?\{{",
            block,
        )
        assert loc_match is not None, f"Locale {locale_key!r} not found in CAPSULE_MESSAGES"
        brace_start = loc_match.end() - 1
        brace_end = _match_balanced_delimiter(block, brace_start, "{", "}")
        inner = block[brace_start + 1 : brace_end]
        entries: dict[str, str] = {}
        for m in re.finditer(r"([A-Za-z0-9_]+)\s*:\s*'((?:\\.|[^'\\])*)'", inner):
            entries[m.group(1)] = bytes(m.group(2), "utf-8").decode("unicode_escape")
        result[locale_key] = entries
    return result


def _blank_preserving_newlines(segment: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in segment)


def _match_balanced_delimiter(source: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    """Return index of matching close_ch, respecting JS/TS string literals and comments."""
    n = len(source)
    i = open_idx
    depth = 0
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            nl = source.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "*":
            end = source.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n - 1


def _find_const_declaration_span(source: str, ident: str) -> tuple[int, int] | None:
    """Find (start, end) span of `const <ident> ... = { ... }` / `Object.freeze({ ... })`."""
    pattern = re.compile(rf"\b(?:export\s+)?const\s+{re.escape(ident)}\b")
    match = pattern.search(source)
    if not match:
        return None
    eq_idx = source.find("=", match.end())
    if eq_idx == -1:
        return None
    # Locate the first `{` or `(` of the RHS initializer.
    i = eq_idx + 1
    n = len(source)
    while i < n and source[i].isspace():
        i += 1
    if source.startswith("Object.freeze", i):
        paren_idx = source.find("(", i)
        if paren_idx == -1:
            return None
        end_idx = _match_balanced_delimiter(source, paren_idx, "(", ")")
    else:
        brace_idx = source.find("{", i)
        if brace_idx == -1:
            return None
        end_idx = _match_balanced_delimiter(source, brace_idx, "{", "}")
    if end_idx + 1 < n and source[end_idx + 1] == ";":
        end_idx += 1
    return (match.start(), end_idx + 1)


def _strip_js_comments(source: str) -> str:
    """Strip // and /* */ comments while preserving string literals and exact line numbers."""
    out: list[str] = []
    n = len(source)
    i = 0
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        # String / template literal: keep verbatim so URLs like https://... are not stripped.
        if ch in ("'", '"', "`"):
            quote = ch
            start = i
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == quote:
                    i += 1
                    break
                i += 1
            out.append(source[start:i])
            continue

        # Single-line comment
        if ch == "/" and nxt == "/":
            nl = source.find("\n", i + 2)
            end = n if nl == -1 else nl
            out.append(" " * (end - i))
            i = end
            continue

        # Multi-line comment
        if ch == "/" and nxt == "*":
            end = source.find("*/", i + 2)
            end = n if end == -1 else end + 2
            out.append(_blank_preserving_newlines(source[i:end]))
            i = end
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _mask_allowed_inline_objects(rel_posix: str, source: str) -> str:
    masked = source
    for ident in ALLOWED_INLINE_OBJECTS.get(rel_posix, ()):
        span = _find_const_declaration_span(masked, ident)
        if span is not None:
            start, end = span
            masked = masked[:start] + _blank_preserving_newlines(masked[start:end]) + masked[end:]
    return masked


def _find_raw_cjk_violations(rel_posix: str, source: str) -> list[str]:
    stripped = _strip_js_comments(source)
    cleaned = _mask_allowed_inline_objects(rel_posix, stripped)
    violations: list[str] = []
    for line_no, line in enumerate(cleaned.splitlines(), start=1):
        if CJK_RE.search(line):
            violations.append(f"{rel_posix}:{line_no}: {line.strip()}")
    return violations


def _iter_source_files_for_cjk_scan() -> list[Path]:
    files: list[Path] = []
    for root in CJK_SCAN_ROOTS:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in (".ts", ".mjs"):
                continue
            rel_posix = path.relative_to(REPO_ROOT).as_posix()
            if ".test." in path.name:
                continue
            if "/i18n/locales/" in rel_posix:
                continue
            files.append(path)
    return files


def _collect_package_nls_keys(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, str):
        for m in NLS_REF_RE.finditer(obj):
            found.add(m.group(1))
    elif isinstance(obj, list):
        for item in obj:
            found.update(_collect_package_nls_keys(item))
    elif isinstance(obj, dict):
        for value in obj.values():
            found.update(_collect_package_nls_keys(value))
    return found


@pytest.mark.parametrize(("label", "en_path", "zh_path", "style"), JSON_CATALOG_SPECS)
def test_json_locale_catalog_symmetry_and_placeholders(
    label: str,
    en_path: Path,
    zh_path: Path,
    style: str,
) -> None:
    assert en_path.is_file(), f"Missing catalog: {en_path}"
    assert zh_path.is_file(), f"Missing catalog: {zh_path}"
    en_data = json.loads(en_path.read_text(encoding="utf-8"))
    zh_data = json.loads(zh_path.read_text(encoding="utf-8"))
    _assert_catalog_pair_symmetry(label, en_data, zh_data, style)


def test_ide_package_json_nls_keys_all_defined() -> None:
    pkg_path = REPO_ROOT / "ide-extension" / "package.json"
    en_nls_path = REPO_ROOT / "ide-extension" / "package.nls.json"
    zh_nls_path = REPO_ROOT / "ide-extension" / "package.nls.zh-cn.json"

    pkg_data = json.loads(pkg_path.read_text(encoding="utf-8"))
    en_nls = json.loads(en_nls_path.read_text(encoding="utf-8"))
    zh_nls = json.loads(zh_nls_path.read_text(encoding="utf-8"))

    referenced_keys = _collect_package_nls_keys(pkg_data)
    assert referenced_keys, "Expected %key% NLS placeholders in ide-extension/package.json"

    missing_en = sorted(referenced_keys - set(en_nls.keys()))
    missing_zh = sorted(referenced_keys - set(zh_nls.keys()))
    assert not missing_en, f"Missing keys in package.nls.json: {missing_en}"
    assert not missing_zh, f"Missing keys in package.nls.zh-cn.json: {missing_zh}"


def test_overlay_capsule_messages_symmetry_and_placeholders() -> None:
    messages = _load_overlay_capsule_messages()
    assert "en" in messages, "overlay/capsule-state.mjs CAPSULE_MESSAGES missing 'en'"
    assert "zh-CN" in messages, "overlay/capsule-state.mjs CAPSULE_MESSAGES missing 'zh-CN'"
    _assert_catalog_pair_symmetry(
        "overlay-capsule",
        messages["en"],
        messages["zh-CN"],
        "simple",
    )


def test_no_raw_cjk_regression_in_frontend_and_overlay_sources() -> None:
    scanned = _iter_source_files_for_cjk_scan()
    assert scanned, "Expected non-empty set of .ts/.mjs files to scan"

    all_violations: list[str] = []
    for path in scanned:
        rel_posix = path.relative_to(REPO_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        all_violations.extend(_find_raw_cjk_violations(rel_posix, source))

    assert not all_violations, (
        "Found raw CJK characters outside i18n catalogs (move to locale files):\n"
        + "\n".join(all_violations)
    )


def test_i18n_gate_helpers_catch_regressions() -> None:
    # Placeholder validation catches mismatch and unclosed braces
    with pytest.raises(AssertionError, match="placeholder mismatch"):
        _assert_catalog_pair_symmetry(
            "synthetic-py",
            {"a": "Hello {name}"},
            {"a": "你好 {user}"},
            "python",
        )
    with pytest.raises(AssertionError, match="malformed"):
        _assert_catalog_pair_symmetry(
            "synthetic-i18next",
            {"a": "Count {{n"},
            {"a": "数量 {{n}}"},
            "i18next",
        )
    with pytest.raises(AssertionError, match="non-empty string"):
        _assert_catalog_pair_symmetry(
            "synthetic-empty",
            {"a": "ok"},
            {"a": "   "},
            "simple",
        )

    # CJK scanner ignores comments, keeps URL strings intact, and flags raw CJK with exact line
    sample = "\n".join(
        [
            "// 中文注释允许存在",
            "/* 多行",
            "   中文注释 */",
            "const url = 'https://example.com/a'; const bad = '裸中文';",
            "const ok = 'English only';",
        ]
    )
    hits = _find_raw_cjk_violations("ui/src/fake.ts", sample)
    assert len(hits) == 1
    assert hits[0].startswith("ui/src/fake.ts:4:")
