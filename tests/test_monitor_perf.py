"""Tests for monitor hot-path caching, single-pass timeline i18n, and secret-redaction fast path."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from castrun import config as config_mod
from castrun import monitor_config as monitor_config_mod
from castrun import security as security_mod
from castrun.i18n import set_runtime_lang
from castrun.models import PlanSpec, RouteDecision, TaskSpec
from castrun.store import RunStore
from castrun.timeline import get_run_live_detail, list_runs, parse_task_timeline


def _unoptimized_redact_secrets(text: str) -> str:
    """Reference regex-only implementation matching original security.redact_secrets semantics."""
    if not text or not isinstance(text, str):
        return text

    out = security_mod._PEM_FULL_RE.sub("[REDACTED:PRIVATE_KEY]", text)
    out = security_mod._PEM_TRUNCATED_RE.sub("[REDACTED:PRIVATE_KEY]", out)

    def _url_repl(m: re.Match[str]) -> str:
        scheme, user, pwd, rest = m.group(1), m.group(2), m.group(3), m.group(4)
        if security_mod._is_placeholder(pwd):
            return m.group(0)
        return f"{scheme}{user}:[REDACTED]@{rest}"

    out = security_mod._URL_USERINFO_RE.sub(_url_repl, out)
    out = security_mod._JWT_RE.sub(
        lambda m: m.group(0) if security_mod._is_placeholder(m.group(0)) else "[REDACTED:JWT]",
        out,
    )
    out = security_mod._NPMRC_AUTH_RE.sub(
        lambda m: m.group(0) if security_mod._is_placeholder(m.group(2)) else f"{m.group(1)}[REDACTED]",
        out,
    )
    for pattern, repl in security_mod._KNOWN_TOKEN_PATTERNS:
        out = pattern.sub(security_mod._redact_token_match(repl), out)

    out = security_mod._AUTH_HEADER_RE.sub(
        lambda m: m.group(0) if security_mod._is_placeholder(m.group(2)) else f"{m.group(1)}[REDACTED]",
        out,
    )
    out = security_mod._SENSITIVE_HEADER_RE.sub(security_mod._redact_sensitive_header_match, out)
    out = security_mod._BEARER_RE.sub(
        lambda m: m.group(0) if security_mod._is_placeholder(m.group(2)) else f"{m.group(1)}[REDACTED]",
        out,
    )
    out = security_mod._JSON_KV_RE.sub(lambda m: security_mod._redact_kv_match(m, mode="json"), out)
    out = security_mod._ENV_KV_RE.sub(lambda m: security_mod._redact_kv_match(m, mode="env"), out)
    out = security_mod._YAML_KV_RE.sub(lambda m: security_mod._redact_kv_match(m, mode="yaml"), out)
    return out


class TestConfigAndMonitorConfigCache(unittest.TestCase):
    def setUp(self) -> None:
        config_mod.clear_config_cache()
        monitor_config_mod.clear_monitor_config_cache()

    def tearDown(self) -> None:
        config_mod.clear_config_cache()
        monitor_config_mod.clear_monitor_config_cache()

    def test_load_config_hits_cache_and_invalidates_on_change_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            home.mkdir()
            cfg_path = home / "config.json"
            cfg_path.write_text(
                '// comment\n{"default_timeout_seconds": 111,}\n',
                encoding="utf-8",
            )

            with patch.object(config_mod, "parse_jsonc", wraps=config_mod.parse_jsonc) as mock_parse:
                c1 = config_mod.load_config(home_override=home)
                c2 = config_mod.load_config(home_override=home)
                c3 = config_mod.load_config(home_override=home)
                self.assertEqual(mock_parse.call_count, 1)
                self.assertEqual(c1["default_timeout_seconds"], 111)
                self.assertEqual(c2["default_timeout_seconds"], 111)
                self.assertEqual(c3["default_timeout_seconds"], 111)

                # Mutating returned dict must not pollute cache
                c1["default_timeout_seconds"] = 99999
                c1["tracks"]["default"]["default_profile"] = "mutated"
                c4 = config_mod.load_config(home_override=home)
                self.assertEqual(mock_parse.call_count, 1)
                self.assertEqual(c4["default_timeout_seconds"], 111)
                self.assertEqual(c4["tracks"]["default"]["default_profile"], "fast")

                # save_config invalidates cache immediately
                c4["default_timeout_seconds"] = 222
                config_mod.save_config(c4, home_override=home)
                c5 = config_mod.load_config(home_override=home)
                self.assertEqual(c5["default_timeout_seconds"], 222)
                self.assertEqual(mock_parse.call_count, 2)

                # External file modification changes stat -> invalidates cache
                cfg_path.write_text(
                    '{"default_timeout_seconds": 3333}\n',
                    encoding="utf-8",
                )
                c6 = config_mod.load_config(home_override=home)
                self.assertEqual(c6["default_timeout_seconds"], 3333)
                self.assertEqual(mock_parse.call_count, 3)

                # Origin overlay caching + init_origin_config invalidation
                origin_path, created = config_mod.init_origin_config("cursor", home_override=home)
                self.assertTrue(created)
                origin_path.write_text('{"default_track": "hard"}\n', encoding="utf-8")
                o1 = config_mod.load_config(home_override=home, origin="cursor")
                o2 = config_mod.load_config(home_override=home, origin="cursor")
                self.assertEqual(o1["default_track"], "hard")
                self.assertEqual(o2["default_track"], "hard")
                self.assertEqual(mock_parse.call_count, 4)

                # force=True overwrites overlay with {} and invalidates cache
                config_mod.init_origin_config("cursor", force=True, home_override=home)
                o3 = config_mod.load_config(home_override=home, origin="cursor")
                self.assertEqual(o3["default_track"], config_mod.DEFAULT_CONFIG["default_track"])

                # init_default_config(force=True) invalidates base cache
                config_mod.init_default_config(force=True, home_override=home)
                c7 = config_mod.load_config(home_override=home)
                self.assertEqual(c7["default_timeout_seconds"], config_mod.DEFAULT_CONFIG["default_timeout_seconds"])

    def test_load_monitor_config_hits_cache_and_invalidates_on_change_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            home.mkdir()
            (home / "config.json").write_text(
                '{"monitor": {"scan_external_sessions": true}}\n',
                encoding="utf-8",
            )
            monitor_path = home / "monitor.json"
            monitor_path.write_text(
                json.dumps({"appearance": {"language": "en"}}),
                encoding="utf-8",
            )

            with (
                patch.object(config_mod, "parse_jsonc", wraps=config_mod.parse_jsonc) as mock_cfg_parse,
                patch.object(monitor_config_mod, "parse_jsonc", wraps=monitor_config_mod.parse_jsonc) as mock_mon_parse,
            ):
                m1 = monitor_config_mod.load_monitor_config(home_override=home)
                m2 = monitor_config_mod.load_monitor_config(home_override=home)
                m3 = monitor_config_mod.load_monitor_config(home_override=home)
                self.assertEqual(mock_cfg_parse.call_count, 1)
                self.assertEqual(mock_mon_parse.call_count, 1)
                self.assertEqual(m1["appearance"]["language"], "en")
                self.assertTrue(m1["integrations"]["scan_external_sessions"])

                # Mutating returned dict must not pollute cache
                m1["appearance"]["language"] = "zh-CN"
                m1["capsule"]["slots"].append("mutated")
                m4 = monitor_config_mod.load_monitor_config(home_override=home)
                self.assertEqual(m4["appearance"]["language"], "en")
                self.assertNotIn("mutated", m4["capsule"]["slots"])
                self.assertEqual(mock_cfg_parse.call_count, 1)
                self.assertEqual(mock_mon_parse.call_count, 1)

                # save_monitor_config invalidates cache
                monitor_config_mod.save_monitor_config(
                    {"appearance": {"language": "zh-CN"}},
                    home_override=home,
                )
                m5 = monitor_config_mod.load_monitor_config(home_override=home)
                self.assertEqual(m5["appearance"]["language"], "zh-CN")
                self.assertEqual(mock_mon_parse.call_count, 2)

                # reset_monitor_config invalidates cache
                monitor_config_mod.reset_monitor_config(home_override=home)
                m6 = monitor_config_mod.load_monitor_config(home_override=home)
                self.assertEqual(m6["appearance"]["language"], "auto")
                self.assertEqual(mock_mon_parse.call_count, 3)

                # External config.json update invalidates monitor cache
                (home / "config.json").write_text(
                    '{"monitor": {"scan_external_sessions": false}}\n',
                    encoding="utf-8",
                )
                # Remove monitor.json so compat fallback is directly visible
                monitor_path.unlink()
                m7 = monitor_config_mod.load_monitor_config(home_override=home)
                self.assertFalse(m7["integrations"]["scan_external_sessions"])

                # Concurrent reads stay safe and consistent
                errors: list[Exception] = []

                def _reader() -> None:
                    try:
                        for _ in range(30):
                            data = monitor_config_mod.load_monitor_config(home_override=home)
                            self.assertIn("appearance", data)
                            cfg = config_mod.load_config(home_override=home)
                            self.assertIn("tracks", cfg)
                    except Exception as exc:  # pragma: no cover
                        errors.append(exc)

                threads = [threading.Thread(target=_reader) for _ in range(6)]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join()
                self.assertEqual(errors, [])


class TestTimelineSingleLangResolution(unittest.TestCase):
    def setUp(self) -> None:
        config_mod.clear_config_cache()
        monitor_config_mod.clear_monitor_config_cache()
        set_runtime_lang(None)

    def tearDown(self) -> None:
        set_runtime_lang(None)
        config_mod.clear_config_cache()
        monitor_config_mod.clear_monitor_config_cache()

    def test_parse_timeline_and_live_detail_resolve_lang_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            store = RunStore(home_override=home)
            plan = PlanSpec(
                run_name="perf-timeline",
                tasks=[TaskSpec(id="t1", prompt="x", workspace=str(root))],
            )
            route = RouteDecision(
                task_id="t1",
                track="default",
                worker="cursor",
                model="model-high",
                agy_pool=None,
                isolation="direct",
                reason="test",
                workspace_path=str(root),
                primary_repo=str(root),
            )
            store.init_run("run-perf-1", plan, [route], status="completed")
            ev_path = store.task_dir("run-perf-1", "t1") / "events.jsonl"
            ev_path.parent.mkdir(parents=True, exist_ok=True)

            lines: list[str] = [
                json.dumps({"event": "init", "init": {"model": "gemini-flash", "cwd": str(root)}}),
            ]
            for i in range(250):
                lines.append(
                    json.dumps(
                        {
                            "type": "tool_call",
                            "subtype": "started",
                            "tool_call": {f"readFile_{i}": {"args": {"path": f"src/file_{i}.py"}}},
                        }
                    )
                )
            lines.append(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "done"}}))
            ev_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            monitor_config_mod.save_monitor_config({"appearance": {"language": "en"}}, home_override=home)

            env_patch = {
                "CASTRUN_HOME": str(home),
                "LANG": "zh_CN.UTF-8",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                os.environ.pop("CASTRUN_LANG", None)
                os.environ.pop("LC_ALL", None)
                os.environ.pop("LC_MESSAGES", None)

                with patch.object(
                    monitor_config_mod,
                    "load_monitor_config",
                    wraps=monitor_config_mod.load_monitor_config,
                ) as mock_load:
                    items = parse_task_timeline([ev_path], max_items=300)
                    self.assertEqual(len(items), 252)
                    self.assertLessEqual(mock_load.call_count, 1)
                    self.assertTrue(items[0]["title"].startswith("Session started"))
                    self.assertTrue(items[1]["title"].startswith("Tool"))

                with patch.object(
                    monitor_config_mod,
                    "load_monitor_config",
                    wraps=monitor_config_mod.load_monitor_config,
                ) as mock_load:
                    detail = get_run_live_detail("run-perf-1", home_override=home)
                    self.assertEqual(len(detail["tasks"][0]["timeline"]), 150)
                    self.assertLessEqual(mock_load.call_count, 1)

                with patch.object(
                    monitor_config_mod,
                    "load_monitor_config",
                    wraps=monitor_config_mod.load_monitor_config,
                ) as mock_load:
                    runs = list_runs(limit=10, home_override=home)
                    self.assertEqual(len(runs), 1)
                    self.assertLessEqual(mock_load.call_count, 1)


class TestSecurityRedactionFastPath(unittest.TestCase):
    def test_kv_trigger_covers_all_sensitive_keys_and_variants(self) -> None:
        for base_key in security_mod._EXACT_SENSITIVE_KEYS:
            parts = base_key.split("_")
            camel = parts[0] + "".join(p.capitalize() for p in parts[1:])
            kebab = base_key.replace("_", "-")
            for variant in (base_key, base_key.upper(), camel, kebab, f"my_{base_key}", f"my-{kebab}"):
                self.assertTrue(
                    security_mod._has_kv_keyword_hint_lower(variant.lower()),
                    msg=f"Substring trigger missed sensitive key variant: {variant!r}",
                )

    def test_fast_path_matches_reference_on_all_secret_patterns(self) -> None:
        pem_full = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEowIBAAKCAQEA1234567890abcdef1234567890abcdef\n"
            "-----END RSA PRIVATE KEY-----"
        )
        pem_trunc = "-----BEGIN EC PRIVATE KEY-----\nMHcCAQEEIABCDEF1234567890abcdef"
        samples = [
            pem_full,
            pem_trunc,
            "postgres://svcuser:SuperS3cr3t!@db.internal:5432/app",
            "https://user:YOUR_PASSWORD@example.com/repo.git",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "//registry.npmjs.org/:_authToken=npm_RealNpmToken1234567890abcdef",
            "sk-ant-api03-RealSecretKeyValue123456",
            "sk-proj-OpenAiProjectSecret987654",
            "sk_live_1234567890abcdef123456",
            "rk_test_1234567890abcdef123456",
            "sk-AbCdEfGhIjKlMnOpQrStUvWxYz12",
            "AIzaSyRealGeminiApiKey1234567890abcd",
            "AKIAIOSFODNN7REALKEY1",
            "LTAI1234567890abcdef",
            "AKID1234567890abcdefghij",
            "ghp_RealGithubToken1234567890abcd",
            "github_pat_1234567890abcdefghij",
            "glpat-RealGitlabToken123456",
            "npm_RealNpmToken1234567890abcdef",
            "hf_RealHfToken1234567890abcdef",
            "gsk_RealGroqToken1234567890abcd",
            "xai-RealXaiToken1234567890abcd",
            "pplx-RealPplxToken1234567890abc",
            "r8_RealReplicateToken1234567890",
            "pypi-RealPypiToken1234567890abc",
            "xoxb-1234567890-abcdef",
            "SG.abcdefghijklmnop.1234567890abcdef",
            "Authorization: Bearer opaque-live-bearer-token-998877",
            "Proxy-Authorization: Basic dXNlcjpzZWNyZXQ=",
            "X-API-Key: header-x-api-key-111222",
            "X-Auth-Token: \"quoted-header-token-333\"",
            "Api-Secret=inline-secret-444",
            "Bearer standalone-bearer-token-11223344",
            json.dumps({"apiKey": "JsonSecretKey!7788", "nested": json.dumps({"dbPassword": "NestedPw!99"})}),
            "export DB_PASSWORD=\"SuperSecretEnvPass!2026\"\nCLIENT_SECRET=plain_env_secret_123",
            "api_key: yaml-secret-value-556677\npassword: 'YamlQuotedPassword!99'",
            "OPENAI_API_KEY=YOUR_OPENAI_API_KEY",
            "className='sk-primary-button-container'",
            "task_id",
            "title_key",
            "cwd=/Users/demo/project",
            "timestamp=2026-12-23T00:00:00Z",
            "plain safe log line with no secrets",
        ]
        for sample in samples:
            self.assertEqual(
                security_mod.redact_secrets(sample),
                _unoptimized_redact_secrets(sample),
                msg=f"Mismatch for sample: {sample!r}",
            )

        # Safe identifier returns identical str object without allocation
        safe = "task_id"
        self.assertIs(security_mod.redact_secrets(safe), safe)

    def test_redact_deep_performance_and_correctness_on_large_safe_json(self) -> None:
        payload = {
            "run_id": "run-perf-large",
            "status": "completed",
            "tasks": [
                {
                    "task_id": f"t{i}",
                    "status": "completed",
                    "timeline": [
                        {
                            "seq": j,
                            "source": "events.jsonl",
                            "kind": "tool",
                            "title": f"Tool: read_file_{j}",
                            "title_key": "tool",
                            "detail": "Path=/Users/demo/project/src/components/DashboardPanel.vue status=done",
                            "timestamp": "12:34:56",
                        }
                        for j in range(100)
                    ],
                }
                for i in range(25)
            ],
        }
        raw_json = json.dumps(payload)
        self.assertGreater(len(raw_json), 400_000)

        t0 = time.perf_counter()
        redacted_obj = security_mod.redact_deep(payload)
        obj_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(redacted_obj, payload)

        t1 = time.perf_counter()
        redacted_str = security_mod.redact_secrets(raw_json)
        fast_str_ms = (time.perf_counter() - t1) * 1000.0
        self.assertIs(redacted_str, raw_json)

        t2 = time.perf_counter()
        ref_str = _unoptimized_redact_secrets(raw_json)
        ref_str_ms = (time.perf_counter() - t2) * 1000.0
        self.assertEqual(redacted_str, ref_str)
        # Fast path should be substantially faster than running all 25 regexes on ~500 KB JSON
        self.assertLess(fast_str_ms, ref_str_ms)
        self.assertLess(obj_ms, 500.0)


if __name__ == "__main__":
    unittest.main()
