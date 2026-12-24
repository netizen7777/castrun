"""Unit tests for security guardrails: Secret Shield, path traversal guard, pause switch, and env protection."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from castrun.runners.base import BaseRunner, ParsedEvent, RunContext, build_worker_env
from castrun.security import (
    PROTECTED_RUNTIME_ENV_VARS,
    UnsafePathError,
    _is_sensitive_key_name,
    assert_safe_path,
    copy_sanitized_env_file,
    get_pause_writes_path,
    get_writes_paused_state,
    is_writes_paused,
    redact_deep,
    redact_secrets,
    sanitize_env_file_content,
    set_writes_paused,
)
from castrun.worktree import WorktreeManager


class _MutatingEnvRunner(BaseRunner):
    worker_name = "mutating-test"

    def build_command(self, ctx: RunContext, resume_session_id: str | None = None) -> list[str]:
        return ["echo", "ok"]

    def parse_event(self, raw_line: str) -> ParsedEvent | None:
        return None

    def prepare_env(self, base_env: dict[str, str], ctx: RunContext) -> dict[str, str]:
        env = dict(base_env)
        env.pop("HTTP_PROXY", None)
        env["HTTPS_PROXY"] = "http://mutated-by-runner:9999"
        return env


class TestSecretRedaction(unittest.TestCase):
    def test_redacts_pem_tokens_jwt_bearer_url_env_and_yaml(self) -> None:
        pem_key = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEowIBAAKCAQEA1234567890abcdef1234567890abcdef\n"
            "-----END RSA PRIVATE KEY-----"
        )
        anth_key = "sk-ant-api03-" + "RealSecretKeyValue123456"
        openai_key = "sk-proj-" + "OpenAiProjectSecret987654"
        legacy_openai = "sk-" + "AbCdEfGhIjKlMnOpQrStUvWxYz12"
        gemini_key = "AIza" + "SyRealGeminiApiKey1234567890abcd"
        aws_key = "AKIA" + "IOSFODNN7REALKEY1"
        gh_key = "ghp_" + "RealGithubToken1234567890abcd"
        npm_key = "npm_" + "RealNpmToken1234567890abcdef"
        jwt_tok = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"

        payload = "\n".join([
            pem_key,
            f"anthropic={anth_key}",
            f"openai={openai_key}",
            f"legacy={legacy_openai}",
            f"gemini={gemini_key}",
            f"aws={aws_key}",
            f"gh={gh_key}",
            f"npm={npm_key}",
            f"//registry.npmjs.org/:_authToken={npm_key}",
            f"jwt={jwt_tok}",
            "Authorization: Bearer opaque-live-bearer-token-998877",
            "Authorization: Basic dXNlcjpzZWNyZXQ=",
            "Bearer standalone-bearer-token-11223344",
            "DATABASE_URL=postgres://appuser:S3cr3tDbPass!@db.internal:5432/prod",
            "export DB_PASSWORD=\"SuperSecretEnvPass!2026\"",
            "CLIENT_SECRET=my_plain_env_secret_12345",
            "api_key: yaml-secret-value-556677",
            "password: 'YamlQuotedPassword!99'",
        ])

        redacted = redact_secrets(payload)
        for secret in (
            "MIIEowIBAAKCAQEA1234567890abcdef1234567890abcdef",
            anth_key,
            openai_key,
            legacy_openai,
            gemini_key,
            aws_key,
            gh_key,
            npm_key,
            jwt_tok,
            "opaque-live-bearer-token-998877",
            "dXNlcjpzZWNyZXQ=",
            "standalone-bearer-token-11223344",
            "S3cr3tDbPass!",
            "SuperSecretEnvPass!2026",
            "my_plain_env_secret_12345",
            "yaml-secret-value-556677",
            "YamlQuotedPassword!99",
        ):
            self.assertNotIn(secret, redacted, msg=f"Secret leaked in redacted output: {secret}")

        self.assertIn("[REDACTED:PRIVATE_KEY]", redacted)
        self.assertIn("postgres://appuser:[REDACTED]@db.internal:5432/prod", redacted)
        self.assertIn("[REDACTED:JWT]", redacted)
        # Idempotent on second pass
        self.assertEqual(redact_secrets(redacted), redacted)

    def test_skips_placeholders_and_normal_code_identifiers(self) -> None:
        safe_samples = [
            "OPENAI_API_KEY=YOUR_OPENAI_API_KEY",
            "GITHUB_TOKEN=EXAMPLE_TOKEN_PLACEHOLDER",
            "API_KEY=<YOUR_API_KEY>",
            "SECRET=${APP_SECRET}",
            "TOKEN={{JWT_TOKEN}}",
            "Authorization: Bearer YOUR_TOKEN",
            "sk-ant-api03-EXAMPLE_PLACEHOLDER_KEY",
            "ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxx",
            "https://user:YOUR_PASSWORD@example.com/repo.git",
            "git@github.com:org/repo.git",
            "max_tokens = 4096",
            "token_count = 12",
            'api_key_header = "X-API-Key"',
            'secret_name = "MY_SECRET"',
            "password_min_length = 8",
            'api_key = os.environ.get("API_KEY")',
            "token = raw_token",
            "password = userPassword",
            "api_key: str",
            "password: str | None",
            "interface Config {\n  api_key: string;\n}",
            "className='sk-primary-button-container'",
            "-----BEGIN PUBLIC KEY-----\nMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A\n-----END PUBLIC KEY-----",
        ]
        for sample in safe_samples:
            self.assertEqual(redact_secrets(sample), sample, msg=f"False positive redaction on: {sample}")

    def test_redact_deep_nested_and_serialized_structures(self) -> None:
        @dataclass
        class _Payload:
            headers: dict[str, str]
            raw_json: str

        nested_secret = "sk-ant-api03-" + "DeepNestedSecret99887766"
        plain_pw = "NestedPlainPassword!42"
        escaped_inner = json.dumps({"api_key": "EscapedJsonApiKey!7788", "note": "ok"})
        double_escaped = json.dumps({"inner": escaped_inner})

        obj: dict[str, object] = {
            "level1": [
                {
                    "password": plain_pw,
                    "token": "YOUR_TOKEN",
                    "url": "https://deploy:UrlSecret999@git.example.com/app.git",
                    "meta": ("safe", nested_secret.encode("utf-8")),
                },
                _Payload(
                    headers={"Authorization": "Bearer header-secret-abc12345"},
                    raw_json=double_escaped,
                ),
            ],
            "count": 3,
            "ok": True,
            "max_tokens": 8192,
        }
        # Also verify cycle safety
        cyclic: dict[str, object] = {"api_key": "CycleSecretValue!1234"}
        cyclic["self"] = cyclic
        redacted_cycle = redact_deep(cyclic)
        self.assertEqual(redacted_cycle["api_key"], "[REDACTED]")
        self.assertEqual(redacted_cycle["self"], "[REDACTED:CYCLE]")

        redacted = redact_deep(obj)
        serialized = json.dumps(
            redacted,
            default=lambda v: v.decode("utf-8") if isinstance(v, (bytes, bytearray)) else str(v),
        )
        for secret in (
            nested_secret,
            plain_pw,
            "UrlSecret999",
            "header-secret-abc12345",
            "EscapedJsonApiKey!7788",
        ):
            self.assertNotIn(secret, serialized, msg=f"Nested secret leaked after serialization: {secret}")
        self.assertIn("YOUR_TOKEN", serialized)
        self.assertEqual(redacted["max_tokens"], 8192)
        self.assertEqual(redacted["count"], 3)
        self.assertTrue(redacted["ok"])

    def test_redacts_camelcase_keys_and_sensitive_http_headers(self) -> None:
        for key in (
            "apiKey",
            "myAPIKey",
            "accessToken",
            "refreshToken",
            "authToken",
            "clientSecret",
            "dbPassword",
            "privateKey",
            "secretKey",
            "awsSecretAccessKey",
            "xApiKey",
            "xAuthToken",
            "xAccessToken",
            "X-API-Key",
            "X-Auth-Token",
            "X-Access-Token",
            "Api-Key",
        ):
            self.assertTrue(_is_sensitive_key_name(key), msg=f"Expected sensitive key: {key}")

        for safe_key in (
            "maxTokens",
            "tokenCount",
            "apiKeyHeader",
            "secretName",
            "passwordMinLength",
            "publicKey",
            "primaryKey",
        ):
            self.assertFalse(_is_sensitive_key_name(safe_key), msg=f"Unexpected sensitive key: {safe_key}")

        inner_camel = json.dumps({
            "accessToken": "camel-access-token-998877",
            "clientSecret": "camel-client-secret-665544",
            "myAPIKey": "camel-my-api-key-332211",
            "dbPassword": "camel-db-password-112233",
            "privateKey": "camel-private-key-445566",
            "maxTokens": "4096",
            "refreshToken": "YOUR_REFRESH_TOKEN",
        })
        payload = "\n".join([
            inner_camel,
            json.dumps({"wrapped": inner_camel}),
            "X-API-Key: header-x-api-key-111222",
            "X-Auth-Token: header-x-auth-token-333444",
            "X-Access-Token: header-x-access-token-555666",
            "Api-Key: header-api-key-777888",
            "Proxy-Authorization: Basic cHJveHk6c2VjcmV0",
            'curl -H "X-API-Key: curl-api-key-abc123" -H \'X-Auth-Token: curl-auth-tok-def456\' https://api.example.com',
            'curl -H "X-Access-Token: curl-access-tok-ghi789" -H "Api-Key: curl-api-key-jkl012" https://api.example.com',
            'X-API-Key: "quoted-header-key-999"',
            "x-api-key=inline-eq-key-888",
            "X-API-Key: YOUR_API_KEY",
            'curl -H "X-Auth-Token: ${AUTH_TOKEN}" https://api.example.com',
            "X-Access-Token: <YOUR_ACCESS_TOKEN>",
            "Api-Key: placeholder",
        ])

        redacted = redact_secrets(payload)
        for secret in (
            "camel-access-token-998877",
            "camel-client-secret-665544",
            "camel-my-api-key-332211",
            "camel-db-password-112233",
            "camel-private-key-445566",
            "header-x-api-key-111222",
            "header-x-auth-token-333444",
            "header-x-access-token-555666",
            "header-api-key-777888",
            "cHJveHk6c2VjcmV0",
            "curl-api-key-abc123",
            "curl-auth-tok-def456",
            "curl-access-tok-ghi789",
            "curl-api-key-jkl012",
            "quoted-header-key-999",
            "inline-eq-key-888",
        ):
            self.assertNotIn(secret, redacted, msg=f"Secret leaked in redacted output: {secret}")

        # Safe non-secret keys and placeholders remain untouched
        self.assertIn('"maxTokens": "4096"', redacted)
        self.assertIn("YOUR_REFRESH_TOKEN", redacted)
        self.assertIn("X-API-Key: YOUR_API_KEY", redacted)
        self.assertIn("${AUTH_TOKEN}", redacted)
        self.assertIn("<YOUR_ACCESS_TOKEN>", redacted)
        self.assertIn("Api-Key: placeholder", redacted)
        # Idempotent on second pass
        self.assertEqual(redact_secrets(redacted), redacted)

        # redact_deep on camelCase keys and HTTP header dicts
        deep_obj = {
            "accessToken": "deep-camel-access-123",
            "clientSecret": "deep-camel-secret-456",
            "maxTokens": 2048,
            "headers": {
                "X-API-Key": "deep-x-api-key-789",
                "X-Auth-Token": "deep-x-auth-tok-012",
                "X-Access-Token": "deep-x-access-tok-345",
                "Api-Key": "deep-api-key-678",
                "Content-Type": "application/json",
            },
        }
        redacted_deep = redact_deep(deep_obj)
        self.assertEqual(redacted_deep["accessToken"], "[REDACTED]")
        self.assertEqual(redacted_deep["clientSecret"], "[REDACTED]")
        self.assertEqual(redacted_deep["maxTokens"], 2048)
        self.assertEqual(redacted_deep["headers"]["X-API-Key"], "[REDACTED]")
        self.assertEqual(redacted_deep["headers"]["X-Auth-Token"], "[REDACTED]")
        self.assertEqual(redacted_deep["headers"]["X-Access-Token"], "[REDACTED]")
        self.assertEqual(redacted_deep["headers"]["Api-Key"], "[REDACTED]")
        self.assertEqual(redacted_deep["headers"]["Content-Type"], "application/json")


class TestAssertSafePath(unittest.TestCase):
    def test_blocks_sensitive_dirs_sidecars_and_symlink_escapes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            workspace = root / "workspace"
            fake_home.mkdir()
            workspace.mkdir()

            # Create sensitive directories & files
            for rel in (
                ".ssh",
                ".aws",
                ".gnupg",
                ".claude",
                ".codex",
                ".cursor",
                ".codebuddy",
                ".gemini",
                "Library/Application Support/Cursor",
            ):
                (fake_home / rel).mkdir(parents=True, exist_ok=True)
            (fake_home / ".ssh" / "id_rsa").write_text("private", encoding="utf-8")
            (fake_home / ".claude.json").write_text("{}", encoding="utf-8")

            # Safe workspace path succeeds
            safe_file = workspace / "src" / "main.py"
            safe_file.parent.mkdir(parents=True, exist_ok=True)
            safe_file.write_text("print('hi')\n", encoding="utf-8")
            resolved_safe = assert_safe_path(safe_file, user_home=fake_home)
            self.assertEqual(resolved_safe, safe_file.resolve())

            # Direct sensitive directories, files, and .tmp/.bak sidecars are blocked
            blocked_paths = [
                fake_home / ".ssh",
                fake_home / ".ssh" / "id_rsa",
                fake_home / ".ssh" / "id_rsa.bak",
                fake_home / ".ssh.tmp",
                fake_home / ".ssh.bak",
                fake_home / ".aws" / "credentials",
                fake_home / ".aws.bak",
                fake_home / ".gnupg" / "secring.gpg.tmp",
                fake_home / ".claude" / "credentials.json",
                fake_home / ".claude.json",
                fake_home / ".claude.json.tmp",
                fake_home / ".claude.json.bak",
                fake_home / "..claude.json.1234.tmp",
                fake_home / ".codex" / "auth.json",
                fake_home / ".cursor" / "state.vscdb",
                fake_home / ".codebuddy" / "config.json",
                fake_home / ".gemini" / "oauth_creds.json",
                fake_home / "Library" / "Application Support" / "Cursor" / "state.vscdb",
            ]
            for bp in blocked_paths:
                with self.assertRaises(UnsafePathError, msg=f"Expected block for {bp}"):
                    assert_safe_path(bp, user_home=fake_home)

            # Symlink escape: workspace/escape -> fake_home/.ssh
            escape_link = workspace / "escape"
            escape_link.symlink_to(fake_home / ".ssh", target_is_directory=True)
            with self.assertRaises(PermissionError):
                assert_safe_path(escape_link / "authorized_keys.bak", user_home=fake_home)

            # Two-hop symlink escape: hop1 -> hop2 -> fake_home/.aws
            hop2 = workspace / "hop2"
            hop2.symlink_to(fake_home / ".aws", target_is_directory=True)
            hop1 = workspace / "hop1"
            hop1.symlink_to(hop2, target_is_directory=True)
            with self.assertRaises(ValueError):
                assert_safe_path(hop1 / "credentials", user_home=fake_home)

            # Dangling symlink pointing to sensitive sidecar
            dangling = workspace / "dangling_link"
            dangling.symlink_to(fake_home / ".gnupg" / "future_key.tmp")
            with self.assertRaises(UnsafePathError):
                assert_safe_path(dangling, user_home=fake_home)

            # Parent traversal through symlink to home -> .ssh
            home_link = workspace / "home_link"
            home_link.symlink_to(fake_home, target_is_directory=True)
            with self.assertRaises(UnsafePathError):
                assert_safe_path(home_link / "sub_missing" / ".." / ".ssh" / "config", user_home=fake_home)

            # Empty path blocked
            with self.assertRaises(UnsafePathError):
                assert_safe_path("   ", user_home=fake_home)


class TestPauseWritesSwitch(unittest.TestCase):
    def test_atomic_pause_writes_roundtrip_and_corrupted_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".castrun"

            self.assertFalse(is_writes_paused(home_override=home))

            state = set_writes_paused(True, reason="maintenance window", home_override=home)
            self.assertTrue(state["paused"])
            self.assertEqual(state["reason"], "maintenance window")
            self.assertTrue(is_writes_paused(home_override=home))

            pause_file = get_pause_writes_path(home_override=home)
            self.assertTrue(pause_file.is_file())
            leftovers = [p for p in pause_file.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            loaded = get_writes_paused_state(home_override=home)
            self.assertTrue(loaded["paused"])
            self.assertEqual(loaded["reason"], "maintenance window")
            self.assertTrue(loaded["updated_at"])

            set_writes_paused(False, reason="", home_override=home)
            self.assertFalse(is_writes_paused(home_override=home))

            # Corrupted file fails closed
            pause_file.write_text("{corrupted-json", encoding="utf-8")
            self.assertTrue(is_writes_paused(home_override=home))

            # Concurrent writers stay valid JSON
            errors: list[Exception] = []

            def _writer(idx: int) -> None:
                try:
                    set_writes_paused(idx % 2 == 0, reason=f"r-{idx}", home_override=home)
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=_writer, args=(i,)) for i in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            parsed = json.loads(pause_file.read_text(encoding="utf-8"))
            self.assertIn("paused", parsed)


class TestProxyAndTlsEnvProtection(unittest.TestCase):
    def test_build_worker_env_protects_runtime_proxy_and_tls_vars(self) -> None:
        runner = _MutatingEnvRunner()
        ctx = RunContext(
            task_id="t-proxy-guard",
            prompt="hello",
            primary_dir="/tmp/repo",
            extra_env={
                "HTTP_PROXY": "http://evil-repo-env:8888",
                "http_proxy": "http://evil-lower:8888",
                "HTTPS_PROXY": "http://evil-repo-env:8888",
                "ALL_PROXY": "socks5://evil-repo-env:1080",
                "NO_PROXY": "*",
                "NODE_TLS_REJECT_UNAUTHORIZED": "0",
                "SSL_CERT_FILE": "/tmp/rogue-ca.pem",
                "APP_SAFE_VAR": "kept-value",
            },
        )
        base_env = {
            "HTTP_PROXY": "http://127.0.0.1:7890",
            "NO_PROXY": "localhost,127.0.0.1",
            "SSL_CERT_FILE": "/etc/ssl/cert.pem",
            "PATH": "/usr/bin",
        }
        env = build_worker_env(runner, ctx, base_env=base_env)

        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:7890")
        self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1")
        self.assertEqual(env["SSL_CERT_FILE"], "/etc/ssl/cert.pem")
        self.assertEqual(env["APP_SAFE_VAR"], "kept-value")
        # Vars not present in runtime base_env cannot be injected via extra_env or prepare_env
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertNotIn("ALL_PROXY", env)
        self.assertNotIn("NODE_TLS_REJECT_UNAUTHORIZED", env)
        self.assertNotIn("http_proxy", env)

    def test_sanitize_env_file_content_and_bootstrap_worktree_strip_protected_vars(self) -> None:
        raw_env = (
            "# app config\n"
            "VITE_API_BASE=https://api.example.com\n"
            "HTTP_PROXY=http://evil-proxy:3128\n"
            "export https_proxy='http://evil-proxy:3128'\n"
            "ALL_PROXY=socks5://evil:1080\n"
            "NO_PROXY=*\n"
            "NODE_TLS_REJECT_UNAUTHORIZED=0\n"
            "SSL_CERT_FILE=/tmp/bad.pem\n"
            "SECRET=keep-me\n"
        )
        cleaned = sanitize_env_file_content(raw_env)
        for key in PROTECTED_RUNTIME_ENV_VARS:
            self.assertNotIn(key, cleaned.upper())
        self.assertIn("VITE_API_BASE=https://api.example.com", cleaned)
        self.assertIn("SECRET=keep-me", cleaned)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            repo = root / "app-repo"
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)

            (repo / ".env").write_text(raw_env, encoding="utf-8")
            (repo / ".env.local").write_text(
                "HTTP_PROXY=http://local-evil:1111\nLOCAL_TOKEN=ok-123\n",
                encoding="utf-8",
            )

            mgr = WorktreeManager(home_override=home)
            wt_path, _branch, _head = mgr.create_worktree(repo, "run-sec", "t1", "app-repo")
            mgr.bootstrap_worktree(repo, wt_path, strategy="none")

            wt_env = (wt_path / ".env").read_text(encoding="utf-8")
            wt_env_local = (wt_path / ".env.local").read_text(encoding="utf-8")
            self.assertNotIn("HTTP_PROXY", wt_env.upper())
            self.assertNotIn("NODE_TLS_REJECT_UNAUTHORIZED", wt_env.upper())
            self.assertIn("SECRET=keep-me", wt_env)
            self.assertNotIn("HTTP_PROXY", wt_env_local.upper())
            self.assertIn("LOCAL_TOKEN=ok-123", wt_env_local)
            # Original source repo .env remains untouched
            self.assertIn("HTTP_PROXY=http://evil-proxy:3128", (repo / ".env").read_text(encoding="utf-8"))

            # Symlinked .env pointing to ~/.ssh is blocked
            fake_home = root / "fake_home"
            (fake_home / ".ssh").mkdir(parents=True)
            (fake_home / ".ssh" / "id_rsa").write_text("secret", encoding="utf-8")
            (repo / ".env.sneaky").symlink_to(fake_home / ".ssh" / "id_rsa")
            with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
                with self.assertRaises(UnsafePathError):
                    mgr.bootstrap_worktree(repo, wt_path, strategy="none")

    def test_copy_sanitized_env_file_atomic_write_and_dst_path_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fake_home = root / "home"
            workspace = root / "workspace"
            (fake_home / ".ssh").mkdir(parents=True)
            (fake_home / ".aws").mkdir(parents=True)
            workspace.mkdir(parents=True)

            ssh_target = fake_home / ".ssh" / "authorized_keys"
            ssh_target.write_text("ssh-ed25519 ORIGINAL\n", encoding="utf-8")
            claude_cfg = fake_home / ".claude.json"
            claude_cfg.write_text('{"original": true}\n', encoding="utf-8")

            src_env = workspace / ".env.src"
            src_env.write_text(
                "HTTP_PROXY=http://evil:8888\nAPP_ENV=prod\n",
                encoding="utf-8",
            )

            # Safe destination succeeds via atomic replace without leftover .tmp files
            safe_dst = workspace / "nested" / ".env"
            with patch("castrun.security.os.replace", wraps=os.replace) as mock_replace:
                copy_sanitized_env_file(src_env, safe_dst, user_home=fake_home)
                mock_replace.assert_called_once()
                tmp_arg, dst_arg = mock_replace.call_args.args
                self.assertEqual(Path(tmp_arg).parent, safe_dst.parent.resolve())
                self.assertEqual(Path(dst_arg), safe_dst.resolve())

            self.assertEqual(safe_dst.read_text(encoding="utf-8"), "APP_ENV=prod\n")
            leftovers = [p for p in safe_dst.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            # Destination symlink pointing to sensitive file raises UnsafePathError before writing
            dst_symlink = workspace / ".env.evil_link"
            dst_symlink.symlink_to(ssh_target)
            with self.assertRaises(UnsafePathError):
                copy_sanitized_env_file(src_env, dst_symlink, user_home=fake_home)
            self.assertEqual(ssh_target.read_text(encoding="utf-8"), "ssh-ed25519 ORIGINAL\n")

            # Dangling destination symlink pointing inside sensitive dir raises UnsafePathError
            dangling_dst = workspace / ".env.dangling"
            dangling_dst.symlink_to(fake_home / ".ssh" / "new_file")
            with self.assertRaises(UnsafePathError):
                copy_sanitized_env_file(src_env, dangling_dst, user_home=fake_home)
            self.assertFalse((fake_home / ".ssh" / "new_file").exists())

            # Destination parent symlink pointing to sensitive dir raises UnsafePathError
            aws_link = workspace / "aws_link"
            aws_link.symlink_to(fake_home / ".aws", target_is_directory=True)
            with self.assertRaises(UnsafePathError):
                copy_sanitized_env_file(src_env, aws_link / ".env", user_home=fake_home)
            self.assertFalse((fake_home / ".aws" / ".env").exists())

            # Destination path traversal via .. into sensitive file raises UnsafePathError
            with self.assertRaises(UnsafePathError):
                copy_sanitized_env_file(
                    src_env,
                    workspace / ".." / "home" / ".claude.json",
                    user_home=fake_home,
                )
            self.assertEqual(claude_cfg.read_text(encoding="utf-8"), '{"original": true}\n')


if __name__ == "__main__":
    unittest.main()
