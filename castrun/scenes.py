"""Declarative Markdown scene loader and user preference store (stdlib only)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from .config import atomic_write_json, get_home_dir, parse_jsonc
from .i18n import t

FOLLOWUP_SEPARATOR = "=== 再来一轮 ==="
BUILTIN_SCENES_DIR = Path(__file__).resolve().parent / "scenes"
BUILTIN_SCENE_IDS: frozenset[str] = frozenset(
    {"ask", "blast-radius", "check", "interrogate", "plan", "review", "scout"}
)
_LOCALIZABLE_SCENE_FIELDS: frozenset[str] = frozenset({"name", "say", "gist", "when", "after"})


@dataclass
class SceneSpec:
    """Parsed scene specification loaded from built-in or user Markdown files."""

    id: str
    no: int = 0
    name: str = ""
    say: str = ""
    gist: str = ""
    when: str = ""
    access: str = "read"
    effort: str = "medium"
    max_rounds: int = 1
    prefer: list[str] = field(default_factory=list)
    diff: bool = False
    task_hint: str = ""
    after: str = ""
    first_prompt: str = ""
    followup_prompt: str | None = None
    models: dict[str, str] = field(default_factory=dict)
    source_path: str = ""
    is_user_override: bool = False


def _unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        inner = text[1:-1]
        if text[0] == '"':
            inner = (
                inner.replace('\\"', '"')
                .replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace("\\\\", "\\")
            )
        return inner
    return text


def _dedupe_preserve_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = str(item).strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def _parse_prefer_value(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return _dedupe_preserve_order([str(item) for item in raw])
    text = str(raw or "").strip()
    if not text:
        return []
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    tokens = [_unquote(tok) for tok in re.split(r"[\s,]+", text) if tok.strip()]
    return _dedupe_preserve_order(tokens)


def _parse_models_value(raw: Any) -> dict[str, str]:
    if isinstance(raw, dict):
        return {
            str(k).strip(): str(v).strip()
            for k, v in raw.items()
            if str(k).strip() and str(v).strip()
        }
    text = str(raw or "").strip()
    if not text:
        return {}
    if text.startswith("{") and text.endswith("}"):
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return {
                str(k).strip(): str(v).strip()
                for k, v in parsed.items()
                if str(k).strip() and str(v).strip()
            }
    result: dict[str, str] = {}
    for token in re.split(r"[\s,]+", text):
        if not token:
            continue
        sep = "=" if "=" in token else (":" if ":" in token else "")
        if not sep:
            continue
        worker, model = token.split(sep, 1)
        w = _unquote(worker)
        m = _unquote(model)
        if w and m:
            result[w] = m
    return result


def _parse_bool(raw: Any, field_name: str) -> bool:
    if isinstance(raw, bool):
        return raw
    text = _unquote(str(raw)).strip().lower()
    if text == "true":
        return True
    if text == "false":
        return False
    raise ValueError(f"Invalid boolean value for '{field_name}': {raw!r} (expected true/false)")


def _parse_int(raw: Any, field_name: str) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    text = _unquote(str(raw)).strip()
    try:
        return int(text)
    except ValueError as exc:
        raise ValueError(f"Invalid integer value for '{field_name}': {raw!r}") from exc


def _split_frontmatter(text: str) -> tuple[list[str], str]:
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1

    if idx >= len(lines) or lines[idx].strip() != "---":
        return [], normalized

    end_idx = None
    for j in range(idx + 1, len(lines)):
        if lines[j].strip() == "---":
            end_idx = j
            break

    if end_idx is None:
        raise ValueError("Unclosed YAML frontmatter: missing closing '---'")

    fm_lines = lines[idx + 1 : end_idx]
    body = "\n".join(lines[end_idx + 1 :])
    return fm_lines, body


def _parse_frontmatter_lines(lines: list[str]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    i = 0
    n = len(lines)

    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue

        if raw_line[0] in (" ", "\t"):
            raise ValueError(f"Unexpected indentation in frontmatter: {raw_line!r}")

        if ":" not in raw_line:
            raise ValueError(f"Invalid frontmatter line (missing ':'): {raw_line!r}")

        key, raw_val = raw_line.split(":", 1)
        key = key.strip()
        val_part = raw_val.strip()

        if val_part in ("|", ">"):
            block_style = val_part
            block_lines: list[str] = []
            i += 1
            while i < n:
                nxt = lines[i]
                if not nxt.strip():
                    block_lines.append("")
                    i += 1
                    continue
                if nxt[0] in (" ", "\t"):
                    block_lines.append(nxt)
                    i += 1
                    continue
                break
            non_empty = [ln for ln in block_lines if ln.strip()]
            min_indent = min((len(ln) - len(ln.lstrip(" \t")) for ln in non_empty), default=0)
            dedented = [ln[min_indent:] if len(ln) >= min_indent else "" for ln in block_lines]
            if block_style == "|":
                meta[key] = "\n".join(dedented).strip()
            else:
                meta[key] = " ".join(ln.strip() for ln in dedented).strip()
            continue

        if not val_part:
            sub_lines: list[str] = []
            i += 1
            while i < n:
                nxt = lines[i]
                if not nxt.strip() or nxt.strip().startswith("#"):
                    i += 1
                    continue
                if nxt[0] in (" ", "\t"):
                    sub_lines.append(nxt.strip())
                    i += 1
                    continue
                break

            if sub_lines and all(item.startswith("- ") or item == "-" for item in sub_lines):
                meta[key] = [_unquote(item[1:].strip()) for item in sub_lines if item != "-"]
            elif sub_lines and all(":" in item for item in sub_lines):
                mapping: dict[str, str] = {}
                for item in sub_lines:
                    sk, sv = item.split(":", 1)
                    if sk.strip():
                        mapping[sk.strip()] = _unquote(sv)
                meta[key] = mapping
            else:
                meta[key] = " ".join(sub_lines).strip()
            continue

        meta[key] = _unquote(val_part)
        i += 1

    return meta


def parse_scene_markdown(
    scene_id: str,
    text: str,
    source_path: str = "",
    is_user_override: bool = False,
) -> SceneSpec:
    """Parse a scene Markdown document with frontmatter and optional follow-up prompt."""
    clean_id = str(scene_id).strip()
    if not clean_id:
        raise ValueError("scene_id must not be empty")

    fm_lines, body = _split_frontmatter(text)
    meta = _parse_frontmatter_lines(fm_lines) if fm_lines else {}

    if FOLLOWUP_SEPARATOR in body:
        first_raw, followup_raw = body.split(FOLLOWUP_SEPARATOR, 1)
        first_prompt = first_raw.strip()
        followup_prompt: str | None = followup_raw.strip() or None
    else:
        first_prompt = body.strip()
        followup_prompt = None

    no = _parse_int(meta["no"], "no") if "no" in meta and str(meta["no"]).strip() else 0
    max_rounds = (
        _parse_int(meta["max_rounds"], "max_rounds")
        if "max_rounds" in meta and str(meta["max_rounds"]).strip()
        else 1
    )
    diff = _parse_bool(meta["diff"], "diff") if "diff" in meta and str(meta["diff"]).strip() else False

    prefer = _parse_prefer_value(meta.get("prefer"))
    models = _parse_models_value(meta.get("models"))
    task_hint = str(meta.get("task_hint") if "task_hint" in meta else meta.get("task", "")).strip()

    return SceneSpec(
        id=clean_id,
        no=no,
        name=str(meta.get("name") or clean_id).strip(),
        say=str(meta.get("say") or "").strip(),
        gist=str(meta.get("gist") or "").strip(),
        when=str(meta.get("when") or "").strip(),
        access=str(meta.get("access") or "read").strip().lower(),
        effort=str(meta.get("effort") or "medium").strip().lower(),
        max_rounds=max_rounds,
        prefer=prefer,
        diff=diff,
        task_hint=task_hint,
        after=str(meta.get("after") or "").strip(),
        first_prompt=first_prompt,
        followup_prompt=followup_prompt,
        models=models,
        source_path=source_path,
        is_user_override=is_user_override,
    )


def get_cast_prefs_path(home_override: Path | str | None = None) -> Path:
    """Return `<home>/cast-prefs.json` without creating parent directories."""
    return get_home_dir(home_override) / "cast-prefs.json"


def _read_cast_prefs(home_override: Path | str | None = None) -> dict[str, dict[str, Any]]:
    prefs_path = get_cast_prefs_path(home_override)
    if not prefs_path.is_file():
        return {}
    content = prefs_path.read_text(encoding="utf-8")
    if not content.strip():
        return {}
    raw = parse_jsonc(content)
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid cast-prefs JSON object in {prefs_path}")

    source = raw.get("scenes") if isinstance(raw.get("scenes"), dict) else raw
    result: dict[str, dict[str, Any]] = {}
    for key, val in source.items():
        if isinstance(val, dict):
            result[str(key).strip()] = dict(val)
    return result


def _apply_pref_to_scene(spec: SceneSpec, pref: dict[str, Any]) -> None:
    if "prefer" in pref and isinstance(pref["prefer"], list):
        spec.prefer = _dedupe_preserve_order([str(x) for x in pref["prefer"]])
    if "models" in pref and isinstance(pref["models"], dict):
        merged_models = dict(spec.models)
        for worker, model in pref["models"].items():
            w = str(worker).strip()
            m = str(model).strip()
            if w and m:
                merged_models[w] = m
        spec.models = merged_models
    if "effort" in pref and isinstance(pref["effort"], str) and pref["effort"].strip():
        spec.effort = pref["effort"].strip().lower()


def load_scenes(home_override: Path | str | None = None) -> dict[str, SceneSpec]:
    """Load built-in scenes, overlay `<home>/scenes/*.md`, and apply `<home>/cast-prefs.json`."""
    scenes: dict[str, SceneSpec] = {}

    if BUILTIN_SCENES_DIR.is_dir():
        for md_path in sorted(BUILTIN_SCENES_DIR.glob("*.md")):
            spec = parse_scene_markdown(
                scene_id=md_path.stem,
                text=md_path.read_text(encoding="utf-8"),
                source_path=str(md_path),
                is_user_override=False,
            )
            scenes[spec.id] = spec

    user_scenes_dir = get_home_dir(home_override) / "scenes"
    if user_scenes_dir.is_dir():
        for md_path in sorted(user_scenes_dir.glob("*.md")):
            spec = parse_scene_markdown(
                scene_id=md_path.stem,
                text=md_path.read_text(encoding="utf-8"),
                source_path=str(md_path),
                is_user_override=True,
            )
            scenes[spec.id] = spec

    prefs_by_scene = _read_cast_prefs(home_override)
    for scene_id, pref in prefs_by_scene.items():
        if scene_id in scenes:
            _apply_pref_to_scene(scenes[scene_id], pref)

    ordered = sorted(
        scenes.values(),
        key=lambda item: (item.no if item.no > 0 else 9999, item.id),
    )
    return {item.id: item for item in ordered}


def get_scene(scene_id: str, home_override: Path | str | None = None) -> SceneSpec:
    """Return a single scene specification by ID or raise KeyError if unknown."""
    scenes = load_scenes(home_override)
    if scene_id not in scenes:
        available = ", ".join(scenes.keys()) or "(none)"
        raise KeyError(f"Unknown scene '{scene_id}'. Available: {available}")
    return scenes[scene_id]


def set_scene_pref(
    scene_id: str,
    *,
    prefer: Sequence[str] | None = None,
    model_map: dict[str, str] | None = None,
    effort: str | None = None,
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Update persistent preferences for a scene in `<home>/cast-prefs.json` atomically."""
    clean_id = str(scene_id).strip()
    if not clean_id:
        raise ValueError("scene_id must not be empty")

    prefs = _read_cast_prefs(home_override)
    entry = dict(prefs.get(clean_id, {}))

    if prefer is not None:
        if isinstance(prefer, str):
            entry["prefer"] = _parse_prefer_value(prefer)
        else:
            entry["prefer"] = _dedupe_preserve_order([str(x) for x in prefer])

    if model_map is not None:
        entry["models"] = {
            str(k).strip(): str(v).strip()
            for k, v in model_map.items()
            if str(k).strip() and str(v).strip()
        }

    if effort is not None:
        norm_effort = str(effort).strip().lower()
        if norm_effort:
            entry["effort"] = norm_effort
        else:
            entry.pop("effort", None)

    if entry:
        prefs[clean_id] = entry
    else:
        prefs.pop(clean_id, None)

    payload = {"scenes": prefs}
    atomic_write_json(get_cast_prefs_path(home_override), payload)
    return payload


def reset_scene_prefs(
    scene_id: str | None = None,
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Clear preferences for one scene or all scenes in `<home>/cast-prefs.json`."""
    if scene_id is None:
        prefs: dict[str, dict[str, Any]] = {}
    else:
        clean_id = str(scene_id).strip()
        prefs = _read_cast_prefs(home_override)
        prefs.pop(clean_id, None)

    payload = {"scenes": prefs}
    atomic_write_json(get_cast_prefs_path(home_override), payload)
    return payload


@lru_cache(maxsize=1)
def _load_builtin_scene_defaults() -> dict[str, dict[str, str]]:
    defaults: dict[str, dict[str, str]] = {}
    if not BUILTIN_SCENES_DIR.is_dir():
        return defaults
    for scene_id in BUILTIN_SCENE_IDS:
        md_path = BUILTIN_SCENES_DIR / f"{scene_id}.md"
        if not md_path.is_file():
            continue
        spec = parse_scene_markdown(
            scene_id=scene_id,
            text=md_path.read_text(encoding="utf-8"),
            source_path=str(md_path),
            is_user_override=False,
        )
        defaults[scene_id] = {
            f: str(getattr(spec, f, "") or "") for f in _LOCALIZABLE_SCENE_FIELDS
        }
    return defaults


def localized_scene_field(scene: SceneSpec, field: str, *, lang: str | None = None) -> str:
    """Return a localized display metadata field for built-in scenes unless user-customized."""
    raw_value = str(getattr(scene, field, "") or "")
    if scene.id not in BUILTIN_SCENE_IDS or field not in _LOCALIZABLE_SCENE_FIELDS:
        return raw_value

    builtin_default = _load_builtin_scene_defaults().get(scene.id, {}).get(field, "")
    if scene.is_user_override:
        if not builtin_default or raw_value != builtin_default:
            return raw_value
    elif not raw_value:
        return raw_value
    elif builtin_default and raw_value != builtin_default:
        return raw_value

    key = f"scene.{scene.id}.{field}"
    translated = t(key, lang=lang)
    return raw_value if translated == key else translated
