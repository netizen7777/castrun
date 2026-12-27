"""Tests for overlay host discovery, JSONC argv patching, lease locks, and CLI."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from castrun.cli import build_parser
from castrun.cli import main as cli_main
from castrun.config import parse_jsonc
from castrun.i18n import use_lang
from castrun.monitor_config import SUPPORTED_OVERLAY_HOSTS, load_monitor_config, save_monitor_config
from castrun.overlay_hosts import (
    HostPlatformPaths,
    OverlayOwnerLeaseKeeper,
    authorize_overlay_host,
    ensure_overlay_owner_lease,
    get_host_candidates,
    get_overlay_diagnostics,
    get_overlay_lock_path,
    get_overlay_status_path,
    patch_argv_jsonc,
    probe_host_port,
    register_overlay_owner,
    start_overlay_daemon,
    stop_overlay_daemon,
    unregister_overlay_owner,
)


class TestOverlayHostPaths(unittest.TestCase):
    def test_macos_paths(self) -> None:
        home = Path("/Users/tester")
        candidates = get_host_candidates(platform_name="darwin", home_dir=home)
        self.assertEqual(tuple(candidates.keys()), SUPPORTED_OVERLAY_HOSTS)

        app_support = home / "Library" / "Application Support"
        self.assertEqual(
            candidates["antigravity_desktop"].devtools_port_candidates,
            (app_support / "Antigravity" / "DevToolsActivePort",),
        )
        self.assertEqual(candidates["antigravity_desktop"].argv_json_path, home / ".antigravity" / "argv.json")
        self.assertEqual(candidates["antigravity_desktop"].origin, "antigravity")

        self.assertEqual(
            candidates["antigravity_ide"].devtools_port_candidates,
            (app_support / "Antigravity IDE" / "DevToolsActivePort",),
        )
        self.assertEqual(candidates["antigravity_ide"].argv_json_path, home / ".antigravity-ide" / "argv.json")

        self.assertEqual(
            candidates["cursor"].devtools_port_candidates,
            (app_support / "Cursor" / "DevToolsActivePort",),
        )
        self.assertEqual(candidates["cursor"].argv_json_path, home / ".cursor" / "argv.json")

        self.assertEqual(
            candidates["codebuddy"].devtools_port_candidates,
            (
                app_support / "CodeBuddy CN" / "DevToolsActivePort",
                app_support / "CodeBuddy" / "DevToolsActivePort",
            ),
        )
        self.assertEqual(candidates["codebuddy"].argv_json_path, home / ".codebuddy" / "argv.json")

        self.assertEqual(
            candidates["vscode"].devtools_port_candidates,
            (app_support / "Code" / "DevToolsActivePort",),
        )
        self.assertEqual(candidates["vscode"].argv_json_path, home / ".vscode" / "argv.json")

    def test_codebuddy_prefers_codebuddycn_argv_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cn_argv = home / ".codebuddycn" / "argv.json"
            cn_argv.parent.mkdir(parents=True)
            cn_argv.write_text("{}\n", encoding="utf-8")
            candidates = get_host_candidates(platform_name="darwin", home_dir=home)
            self.assertEqual(candidates["codebuddy"].argv_json_path, cn_argv)

    def test_linux_paths_with_and_without_xdg(self) -> None:
        home = Path("/home/tester")
        default_linux = get_host_candidates(platform_name="linux", home_dir=home, env={})
        self.assertEqual(
            default_linux["cursor"].devtools_port_candidates,
            (home / ".config" / "Cursor" / "DevToolsActivePort",),
        )
        self.assertEqual(default_linux["cursor"].argv_json_path, home / ".cursor" / "argv.json")

        custom_xdg = get_host_candidates(
            platform_name="linux",
            home_dir=home,
            env={"XDG_CONFIG_HOME": "/srv/xdg"},
        )
        self.assertEqual(
            custom_xdg["vscode"].devtools_port_candidates,
            (Path("/srv/xdg") / "Code" / "DevToolsActivePort",),
        )
        self.assertEqual(
            custom_xdg["codebuddy"].devtools_port_candidates,
            (
                Path("/srv/xdg") / "CodeBuddy CN" / "DevToolsActivePort",
                Path("/srv/xdg") / "CodeBuddy" / "DevToolsActivePort",
            ),
        )

    def test_windows_paths_with_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_profile = root / "Users" / "Alice"
            appdata = user_profile / "AppData" / "Roaming"
            win = get_host_candidates(
                platform_name="win32",
                env={"USERPROFILE": str(user_profile), "APPDATA": str(appdata)},
            )
            self.assertEqual(
                win["cursor"].devtools_port_candidates,
                (appdata / "Cursor" / "DevToolsActivePort",),
            )
            self.assertEqual(win["cursor"].argv_json_path, user_profile / ".cursor" / "argv.json")
            self.assertEqual(
                win["antigravity_desktop"].devtools_port_candidates,
                (appdata / "Antigravity" / "DevToolsActivePort",),
            )
            self.assertEqual(
                win["antigravity_ide"].argv_json_path,
                user_profile / ".antigravity-ide" / "argv.json",
            )


class TestPatchArgvJsonc(unittest.TestCase):
    def test_empty_and_whitespace_creates_commented_jsonc(self) -> None:
        patched, changed = patch_argv_jsonc("")
        self.assertTrue(changed)
        self.assertIn("//", patched)
        self.assertEqual(parse_jsonc(patched), {"remote-debugging-port": "0"})

        # Idempotent on second call
        patched2, changed2 = patch_argv_jsonc(patched)
        self.assertFalse(changed2)
        self.assertEqual(patched2, patched)

    def test_preserves_line_and_block_comments_and_inline_comment(self) -> None:
        original = (
            "// Top comment\n"
            "{\n"
            "    /* Keep this block comment */\n"
            '    "enable-crash-reporter": true // inline comment after value\n'
            "}\n"
        )
        patched, changed = patch_argv_jsonc(original)
        self.assertTrue(changed)
        self.assertIn("// Top comment", patched)
        self.assertIn("/* Keep this block comment */", patched)
        self.assertIn("// inline comment after value", patched)
        self.assertIn('    "remote-debugging-port": "0"', patched)
        parsed = parse_jsonc(patched)
        self.assertEqual(
            parsed,
            {"enable-crash-reporter": True, "remote-debugging-port": "0"},
        )

        # Second call is byte-for-byte idempotent
        patched_again, changed_again = patch_argv_jsonc(patched)
        self.assertFalse(changed_again)
        self.assertEqual(patched_again, patched)

    def test_preserves_existing_trailing_comma_without_doubling(self) -> None:
        original = (
            "{\n"
            '  "locale": "zh-cn",\n'
            "  // trailing comment\n"
            "}\n"
        )
        patched, changed = patch_argv_jsonc(original)
        self.assertTrue(changed)
        self.assertNotIn(",,", patched)
        self.assertIn("// trailing comment", patched)
        self.assertEqual(
            parse_jsonc(patched),
            {"locale": "zh-cn", "remote-debugging-port": "0"},
        )

    def test_existing_top_level_key_is_untouched_even_with_custom_value(self) -> None:
        original = (
            "// do not touch\n"
            "{\n"
            '  "remote-debugging-port": "9222",\n'
            '  "locale": "en"\n'
            "}\n"
        )
        patched, changed = patch_argv_jsonc(original)
        self.assertFalse(changed)
        self.assertEqual(patched, original)

    def test_nested_same_key_does_not_prevent_top_level_patch(self) -> None:
        original = (
            "{\n"
            '  "nested": {\n'
            '    "remote-debugging-port": "9333"\n'
            "  },\n"
            '  "commented": "/* not a comment */"\n'
            "}\n"
        )
        patched, changed = patch_argv_jsonc(original)
        self.assertTrue(changed)
        parsed = parse_jsonc(patched)
        self.assertEqual(parsed["remote-debugging-port"], "0")
        self.assertEqual(parsed["nested"]["remote-debugging-port"], "9333")
        self.assertEqual(parsed["commented"], "/* not a comment */")

    def test_empty_object_and_single_line_object(self) -> None:
        empty_patched, changed1 = patch_argv_jsonc("{}\n")
        self.assertTrue(changed1)
        self.assertEqual(parse_jsonc(empty_patched), {"remote-debugging-port": "0"})

        inline_patched, changed2 = patch_argv_jsonc('{"locale": "en"}')
        self.assertTrue(changed2)
        self.assertEqual(
            parse_jsonc(inline_patched),
            {"locale": "en", "remote-debugging-port": "0"},
        )

    def test_commented_out_key_comments_only_crlf_and_malformed(self) -> None:
        commented_out = (
            "{\r\n"
            '  // "remote-debugging-port": "9222"\r\n'
            '  "locale": "zh-cn"\r\n'
            "}\r\n"
        )
        patched, changed = patch_argv_jsonc(commented_out)
        self.assertTrue(changed)
        self.assertIn("\r\n", patched)
        self.assertIn('// "remote-debugging-port": "9222"', patched)
        self.assertEqual(
            parse_jsonc(patched),
            {"locale": "zh-cn", "remote-debugging-port": "0"},
        )

        comments_only = "// header only\n"
        patched_only, changed_only = patch_argv_jsonc(comments_only)
        self.assertTrue(changed_only)
        self.assertIn("// header only", patched_only)
        self.assertEqual(parse_jsonc(patched_only), {"remote-debugging-port": "0"})

        with self.assertRaises(ValueError):
            patch_argv_jsonc('{"locale": "en"\n')


class TestProbeHostPort(unittest.TestCase):
    def _make_paths(self, root: Path, host_id: str = "cursor") -> HostPlatformPaths:
        return HostPlatformPaths(
            host_id=host_id,
            label="Cursor",
            origin="cursor",
            devtools_port_candidates=(root / "app_support" / "Cursor" / "DevToolsActivePort",),
            argv_json_path=root / ".cursor" / "argv.json",
            app_install_candidates=(root / "Applications" / "Cursor.app",),
        )

    def test_probe_four_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = self._make_paths(root)

            # 1. not_installed
            res_not_inst = probe_host_port("cursor", paths=paths, http_probe=lambda _p: True)
            self.assertEqual(res_not_inst["status"], "not_installed")
            self.assertIsNone(res_not_inst["port"])
            self.assertFalse(res_not_inst["mounted"])
            self.assertFalse(res_not_inst["authorized"])

            # 2. port_disabled (installed app exists, no DevToolsActivePort)
            paths.app_install_candidates[0].mkdir(parents=True)
            res_disabled = probe_host_port("cursor", paths=paths, http_probe=lambda _p: True)
            self.assertEqual(res_disabled["status"], "port_disabled")
            self.assertIsNone(res_disabled["port"])

            # 3. stale_port (port file exists, probe fails)
            port_file = paths.devtools_port_candidates[0]
            port_file.parent.mkdir(parents=True, exist_ok=True)
            port_file.write_text("9229\n/devtools/browser/abc\n", encoding="utf-8")
            res_stale = probe_host_port("cursor", paths=paths, http_probe=lambda _p: False)
            self.assertEqual(res_stale["status"], "stale_port")
            self.assertEqual(res_stale["port"], 9229)
            self.assertEqual(res_stale["port_file"], str(port_file))

            # 4. connected (port file exists, probe succeeds, mounted & authorized)
            probed_ports: list[int] = []

            def _ok_probe(port: int) -> dict[str, str]:
                probed_ports.append(port)
                return {"Browser": "Chrome/130"}

            res_conn = probe_host_port(
                "cursor",
                paths=paths,
                http_probe=_ok_probe,
                mounted_hosts={"cursor"},
                authorized_hosts={"cursor"},
            )
            self.assertEqual(probed_ports, [9229])
            self.assertEqual(res_conn["status"], "connected")
            self.assertEqual(res_conn["port"], 9229)
            self.assertTrue(res_conn["mounted"])
            self.assertTrue(res_conn["authorized"])
            self.assertEqual(res_conn["host"], "cursor")
            self.assertEqual(res_conn["origin"], "cursor")
            self.assertEqual(res_conn["argv_path"], str(paths.argv_json_path))
            self.assertTrue(bool(res_conn["hint"]))
            self.assertEqual(res_conn["hint_code"], "mounted")
            self.assertEqual(res_conn["hint_params"], {})

    def test_probe_all_six_hint_codes_bilingual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = self._make_paths(root)
            port_file = paths.devtools_port_candidates[0]

            # Helper runs a probe in both zh-CN and en and checks hint_code/params/hint
            def _assert_case(
                expected_code: str,
                zh_substr: str,
                en_substr: str,
                **kwargs: object,
            ) -> None:
                with use_lang("zh-CN"):
                    zh_res = probe_host_port("cursor", paths=paths, **kwargs)  # type: ignore[arg-type]
                with use_lang("en"):
                    en_res = probe_host_port("cursor", paths=paths, **kwargs)  # type: ignore[arg-type]
                self.assertEqual(zh_res["hint_code"], expected_code)
                self.assertEqual(en_res["hint_code"], expected_code)
                self.assertEqual(zh_res["hint_params"], {})
                self.assertEqual(en_res["hint_params"], {})
                self.assertIn(zh_substr, zh_res["hint"])
                self.assertIn(en_substr, en_res["hint"])
                self.assertNotEqual(zh_res["hint"], en_res["hint"])

            # 1. not_installed
            _assert_case("not_installed", "未检测到", "not detected", http_probe=lambda _p: True)

            # 2. port_disabled (installed, unauthorized)
            paths.app_install_candidates[0].mkdir(parents=True)
            _assert_case("port_disabled", "未开启远程调试端口", "disabled", http_probe=lambda _p: True)

            # 3. patched_restart_required (installed, authorized)
            _assert_case(
                "patched_restart_required",
                "已写入调试端口配置",
                "restart the host app to apply",
                http_probe=lambda _p: True,
                authorized_hosts={"cursor"},
            )

            # 4. stale_port
            port_file.parent.mkdir(parents=True, exist_ok=True)
            port_file.write_text("9229\n/devtools/browser/abc\n", encoding="utf-8")
            _assert_case("stale_port", "残留 DevToolsActivePort", "Stale DevToolsActivePort", http_probe=lambda _p: False)

            # 5. ready_waiting (connected, not mounted)
            _assert_case("ready_waiting", "等待守护进程挂载", "waiting for daemon to mount", http_probe=lambda _p: True)

            # 6. mounted (connected, mounted)
            _assert_case(
                "mounted",
                "已连接并挂载顶栏胶囊",
                "Top-bar Capsule mounted",
                http_probe=lambda _p: True,
                mounted_hosts={"cursor"},
            )

    def test_probe_invalid_host_raises(self) -> None:
        with self.assertRaises(ValueError):
            probe_host_port("unknown_ide")

    def test_probe_corrupt_port_file_and_no_proxy_http_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = self._make_paths(root)
            port_file = paths.devtools_port_candidates[0]
            port_file.parent.mkdir(parents=True, exist_ok=True)
            port_file.write_text("not-a-port\n", encoding="utf-8")

            res_bad = probe_host_port("cursor", paths=paths, http_probe=lambda _p: True)
            self.assertEqual(res_bad["status"], "stale_port")
            self.assertIsNone(res_bad["port"])

            port_file.write_text("9225\n/devtools/browser/xyz\n", encoding="utf-8")

            class _FakeResp:
                status = 200

                def __enter__(self) -> "_FakeResp":
                    return self

                def __exit__(self, *_args: object) -> bool:
                    return False

                def read(self) -> bytes:
                    return b'{"Browser":"Electron"}'

            captured_urls: list[tuple[str, float]] = []

            class _FakeOpener:
                def open(self, req: object, timeout: float = 0.0) -> _FakeResp:
                    captured_urls.append((getattr(req, "full_url", ""), timeout))
                    return _FakeResp()

            with patch("castrun.overlay_hosts.urllib.request.build_opener", return_value=_FakeOpener()) as build_mock:
                res_default = probe_host_port("cursor", paths=paths)
                self.assertEqual(res_default["status"], "connected")
                self.assertEqual(captured_urls, [("http://127.0.0.1:9225/json/version", 0.4)])
                handler = build_mock.call_args[0][0]
                self.assertEqual(handler.proxies, {})


class TestAuthorizeAndLeaseManagement(unittest.TestCase):
    def test_authorize_overlay_host_idempotent_and_persists_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            argv_path = root / ".cursor" / "argv.json"
            argv_path.parent.mkdir(parents=True)
            argv_path.write_text('// user note\n{\n  "locale": "zh-cn"\n}\n', encoding="utf-8")

            with use_lang("zh-CN"):
                first = authorize_overlay_host(
                    "cursor",
                    home_override=home,
                    argv_path_override=argv_path,
                )
            self.assertTrue(first["ok"])
            self.assertEqual(first["host"], "cursor")
            self.assertEqual(first["argv_path"], str(argv_path))
            self.assertTrue(first["patched"])
            self.assertFalse(first["already_configured"])
            self.assertTrue(first["requires_restart"])
            self.assertEqual(first["message_code"], "patched_restart")
            self.assertEqual(
                first["message_params"],
                {"host": "cursor", "key": "remote-debugging-port", "argv_path": str(argv_path)},
            )
            self.assertIn("已为 cursor 写入 remote-debugging-port", first["message"])

            written = argv_path.read_text(encoding="utf-8")
            self.assertIn("// user note", written)
            self.assertEqual(parse_jsonc(written)["remote-debugging-port"], "0")
            cfg = load_monitor_config(home_override=home)
            self.assertEqual(cfg["service"]["authorized_hosts"], ["cursor"])

            # Second call is idempotent (verify English message too)
            with use_lang("en"):
                second = authorize_overlay_host(
                    "cursor",
                    home_override=home,
                    argv_path_override=argv_path,
                )
            self.assertTrue(second["ok"])
            self.assertFalse(second["patched"])
            self.assertTrue(second["already_configured"])
            self.assertEqual(second["message_code"], "already_configured")
            self.assertEqual(
                second["message_params"],
                {"host": "cursor", "key": "remote-debugging-port", "argv_path": str(argv_path)},
            )
            self.assertIn("already has remote-debugging-port configured", second["message"])
            self.assertEqual(argv_path.read_text(encoding="utf-8"), written)
            cfg2 = load_monitor_config(home_override=home)
            self.assertEqual(cfg2["service"]["authorized_hosts"], ["cursor"])

            # Verify English patched_restart and Chinese already_configured
            argv_en = root / ".vscode" / "argv.json"
            with use_lang("en"):
                first_en = authorize_overlay_host(
                    "vscode",
                    home_override=home,
                    argv_path_override=argv_en,
                )
            self.assertEqual(first_en["message_code"], "patched_restart")
            self.assertIn("Wrote remote-debugging-port for vscode", first_en["message"])
            with use_lang("zh-CN"):
                second_zh = authorize_overlay_host(
                    "vscode",
                    home_override=home,
                    argv_path_override=argv_en,
                )
            self.assertEqual(second_zh["message_code"], "already_configured")
            self.assertIn("vscode 已存在 remote-debugging-port 配置", second_zh["message"])

            with self.assertRaises(ValueError):
                authorize_overlay_host("not_a_host", home_override=home)

    def test_owner_lease_prunes_dead_pids_and_graceful_spawn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            lock_path = get_overlay_lock_path(home)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text(
                json.dumps(
                    {
                        "pid": 999999,
                        "admin_port": 28891,
                        "standalone": False,
                        "owners": [
                            {"kind": "mcp", "pid": 888888},
                            {"kind": "ide_bridge", "pid": 11111},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            alive_pids = {11111, 22222}

            with (
                patch.dict(os.environ, {"CASTRUN_DISABLE_OVERLAY_AUTOSTART": "0"}, clear=False),
                patch("castrun.overlay_hosts.platform_utils.pid_alive", side_effect=lambda p: p in alive_pids),
                patch("castrun.overlay_hosts._spawn_overlay_daemon", return_value=(None, "node missing")) as spawn_mock,
            ):
                reg = register_overlay_owner(
                    "mcp",
                    22222,
                    home_override=home,
                    spawn_if_needed=True,
                )
                spawn_mock.assert_called_once()
                self.assertFalse(reg["spawned"])
                self.assertIsNone(reg["daemon_pid"])
                owner_pairs = {(o["kind"], o["pid"]) for o in reg["owners"]}
                self.assertEqual(owner_pairs, {("ide_bridge", 11111), ("mcp", 22222)})

                # Disabled capsule prevents auto-spawn
                save_monitor_config({"capsule": {"enabled": False}}, home_override=home)
                spawn_mock.reset_mock()
                register_overlay_owner("mcp", 22222, home_override=home, spawn_if_needed=True)
                spawn_mock.assert_not_called()

                # CASTRUN_DISABLE_OVERLAY_AUTOSTART=1 also suppresses auto-spawn
                save_monitor_config({"capsule": {"enabled": True}}, home_override=home)
                with patch.dict(os.environ, {"CASTRUN_DISABLE_OVERLAY_AUTOSTART": "1"}, clear=False):
                    register_overlay_owner("mcp", 22222, home_override=home, spawn_if_needed=True)
                    spawn_mock.assert_not_called()

                # Successful auto-spawn persists daemon pid in lock file
                alive_pids.add(33333)
                spawn_mock.return_value = (33333, None)
                with patch.dict(os.environ, {"CASTRUN_DISABLE_OVERLAY_AUTOSTART": "0"}, clear=False):
                    reg_spawned = register_overlay_owner("mcp", 22222, home_override=home, spawn_if_needed=True)
                self.assertTrue(reg_spawned["spawned"])
                self.assertEqual(reg_spawned["daemon_pid"], 33333)
                self.assertTrue(reg_spawned["daemon_running"])

                # Unregister removes target owner while keeping remaining alive owner
                unreg = unregister_overlay_owner("mcp", 22222, home_override=home)
                self.assertTrue(unreg["removed"])
                remaining = {(o["kind"], o["pid"]) for o in unreg["owners"]}
                self.assertEqual(remaining, {("ide_bridge", 11111)})

    def test_start_stop_and_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            fake_home_dir = root / "userhome"
            fake_home_dir.mkdir()
            alive_pids: set[int] = set()

            def _fake_spawn(_home: Path, _port: int, *, standalone: bool = False) -> tuple[int | None, str | None]:
                alive_pids.add(54321)
                return 54321, None

            def _fake_terminate(pid: int, *, force: bool = False) -> bool:
                alive_pids.discard(pid)
                return True

            with (
                patch("castrun.overlay_hosts._spawn_overlay_daemon", side_effect=_fake_spawn),
                patch("castrun.overlay_hosts.platform_utils.pid_alive", side_effect=lambda p: p in alive_pids),
                patch("castrun.overlay_hosts.platform_utils.terminate_pid_tree", side_effect=_fake_terminate),
            ):
                started = start_overlay_daemon(home_override=home, standalone=True, admin_port=28999)
                self.assertTrue(started["ok"])
                self.assertTrue(started["started"])
                self.assertEqual(started["pid"], 54321)
                self.assertEqual(started["admin_port"], 28999)

                # Starting again reports already_running
                again = start_overlay_daemon(home_override=home, standalone=True, admin_port=28999)
                self.assertTrue(again["ok"])
                self.assertTrue(again["already_running"])
                self.assertFalse(again["started"])

                # Status file reflects mounted hosts in diagnostics
                status_path = get_overlay_status_path(home)
                status_path.write_text(
                    json.dumps(
                        {
                            "pid": 54321,
                            "admin_port": 28999,
                            "mounted_hosts": ["cursor"],
                            "updated_at": "2026-12-22T12:00:00Z",
                        }
                    ),
                    encoding="utf-8",
                )
                diag = get_overlay_diagnostics(
                    home_override=home,
                    platform_name="linux",
                    home_dir=fake_home_dir,
                    env={},
                    http_probe=lambda _p: False,
                )
                self.assertTrue(diag["daemon"]["running"])
                self.assertEqual(diag["daemon"]["pid"], 54321)
                self.assertEqual(diag["daemon"]["mounted_hosts"], ["cursor"])
                self.assertEqual(len(diag["hosts"]), len(SUPPORTED_OVERLAY_HOSTS))
                cursor_entry = next(h for h in diag["hosts"] if h["host"] == "cursor")
                self.assertTrue(cursor_entry["mounted"])

                stopped = stop_overlay_daemon(home_override=home)
                self.assertTrue(stopped["ok"])
                self.assertTrue(stopped["stopped"])
                self.assertFalse(get_overlay_lock_path(home).exists())
                self.assertIn("54321", stopped["message"])

                # Daemon start/stop bilingual messages
                with use_lang("en"):
                    not_running_en = stop_overlay_daemon(home_override=home)
                self.assertEqual(not_running_en["message"], "Overlay daemon is not running.")
                with use_lang("zh-CN"):
                    not_running_zh = stop_overlay_daemon(home_override=home)
                self.assertEqual(not_running_zh["message"], "overlay 守护进程未在运行。")

                with (
                    patch("castrun.overlay_hosts._spawn_overlay_daemon", return_value=(None, None)),
                    use_lang("en"),
                ):
                    spawn_fail_en = start_overlay_daemon(home_override=home)
                self.assertEqual(spawn_fail_en["error"], "Failed to spawn overlay daemon")
                with (
                    patch("castrun.overlay_hosts._spawn_overlay_daemon", return_value=(None, None)),
                    use_lang("zh-CN"),
                ):
                    spawn_fail_zh = start_overlay_daemon(home_override=home)
                self.assertEqual(spawn_fail_zh["error"], "无法启动 overlay 守护进程")

                get_overlay_lock_path(home).write_text(json.dumps({"pid": 65432}), encoding="utf-8")
                with (
                    patch("castrun.overlay_hosts.platform_utils.pid_alive", return_value=True),
                    patch("castrun.overlay_hosts.platform_utils.terminate_pid_tree", return_value=False),
                    patch("castrun.overlay_hosts.time.sleep"),
                    use_lang("en"),
                ):
                    sig_en = stop_overlay_daemon(home_override=home)
                self.assertEqual(sig_en["message"], "Sent stop signal to pid=65432.")
                get_overlay_lock_path(home).write_text(json.dumps({"pid": 65432}), encoding="utf-8")
                with (
                    patch("castrun.overlay_hosts.platform_utils.pid_alive", return_value=True),
                    patch("castrun.overlay_hosts.platform_utils.terminate_pid_tree", return_value=False),
                    patch("castrun.overlay_hosts.time.sleep"),
                    use_lang("zh-CN"),
                ):
                    sig_zh = stop_overlay_daemon(home_override=home)
                self.assertEqual(sig_zh["message"], "已向 pid=65432 发送停止信号。")

    def test_stop_preserves_live_owners_and_start_promotes_standalone_when_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            lock_path = get_overlay_lock_path(home)
            status_path = get_overlay_status_path(home)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text(
                json.dumps(
                    {
                        "pid": 55555,
                        "admin_port": 28891,
                        "standalone": False,
                        "owners": [
                            {"kind": "mcp", "pid": 11111},
                            {"kind": "ide_bridge", "pid": 99999},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            status_path.write_text(json.dumps({"pid": 55555, "mounted_hosts": ["cursor"]}), encoding="utf-8")

            alive_pids = {55555, 11111}
            spawn_calls: list[tuple[int, bool]] = []

            def _fake_terminate(pid: int, *, force: bool = False) -> bool:
                alive_pids.discard(pid)
                return True

            def _fake_spawn(_home: Path, port: int, *, standalone: bool = False) -> tuple[int | None, str | None]:
                spawn_calls.append((port, standalone))
                new_pid = 60000 + len(spawn_calls)
                alive_pids.add(new_pid)
                return new_pid, None

            with (
                patch("castrun.overlay_hosts.platform_utils.pid_alive", side_effect=lambda p: p in alive_pids),
                patch("castrun.overlay_hosts.platform_utils.terminate_pid_tree", side_effect=_fake_terminate),
                patch("castrun.overlay_hosts._spawn_overlay_daemon", side_effect=_fake_spawn),
            ):
                stopped = stop_overlay_daemon(home_override=home)
                self.assertTrue(stopped["stopped"])
                self.assertFalse(status_path.exists())
                # Live owner 11111 is preserved while dead 99999 is pruned and daemon pid is cleared
                self.assertTrue(lock_path.exists())
                preserved = json.loads(lock_path.read_text(encoding="utf-8"))
                self.assertIsNone(preserved["pid"])
                self.assertFalse(preserved["standalone"])
                self.assertEqual([(o["kind"], o["pid"]) for o in preserved["owners"]], [("mcp", 11111)])

                # Starting with live owners keeps standalone=False
                started_with_owner = start_overlay_daemon(home_override=home, standalone=False)
                self.assertTrue(started_with_owner["started"])
                self.assertFalse(started_with_owner["standalone"])
                self.assertEqual(spawn_calls[-1], (28891, False))

                # Once all owners exit and daemon stops, lock is removed
                alive_pids.discard(11111)
                stop_overlay_daemon(home_override=home)
                self.assertFalse(lock_path.exists())

                # Manual start without live owners auto-promotes to standalone=True to prevent 10s lease self-exit
                started_empty = start_overlay_daemon(home_override=home, standalone=False)
                self.assertTrue(started_empty["started"])
                self.assertTrue(started_empty["standalone"])
                self.assertEqual(spawn_calls[-1], (28891, True))
                lock_after = json.loads(lock_path.read_text(encoding="utf-8"))
                self.assertTrue(lock_after["standalone"])

    def test_ensure_overlay_owner_lease_and_background_keeper_self_heal(self) -> None:
        import time as _time

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / ".castrun"
            lock_path = get_overlay_lock_path(home)
            alive_pids = {44444}
            spawn_count = 0

            def _fake_spawn(_home: Path, _port: int, *, standalone: bool = False) -> tuple[int | None, str | None]:
                nonlocal spawn_count
                spawn_count += 1
                pid = 77000 + spawn_count
                alive_pids.add(pid)
                return pid, None

            with (
                patch.dict(os.environ, {"CASTRUN_DISABLE_OVERLAY_AUTOSTART": "0"}, clear=False),
                patch("castrun.overlay_hosts.platform_utils.pid_alive", side_effect=lambda p: p in alive_pids),
                patch("castrun.overlay_hosts._spawn_overlay_daemon", side_effect=_fake_spawn),
            ):
                # 1. Initial register spawns daemon 77001
                reg = register_overlay_owner("mcp", 44444, home_override=home, spawn_if_needed=True)
                self.assertEqual(reg["daemon_pid"], 77001)
                self.assertEqual(spawn_count, 1)

                # 2. Healthy fast path does not call register_fn or write disk
                called = False

                def _fail_register(*_args: object, **_kwargs: object) -> dict[str, object]:
                    nonlocal called
                    called = True
                    return {}

                fast = ensure_overlay_owner_lease(
                    "mcp",
                    44444,
                    home_override=home,
                    spawn_if_needed=True,
                    register_fn=_fail_register,
                )
                self.assertFalse(fast["repaired"])
                self.assertFalse(called)
                self.assertEqual(fast["daemon_pid"], 77001)

                # 3. Missing lock or dead daemon triggers repair and respawn
                alive_pids.discard(77001)
                healed = ensure_overlay_owner_lease(
                    "mcp",
                    44444,
                    home_override=home,
                    spawn_if_needed=True,
                )
                self.assertTrue(healed["repaired"])
                self.assertEqual(healed["daemon_pid"], 77002)
                self.assertEqual(spawn_count, 2)

                # 4. Disabled capsule + self present -> fast path does not spawn
                alive_pids.discard(77002)
                save_monitor_config({"capsule": {"enabled": False}}, home_override=home)
                no_spawn = ensure_overlay_owner_lease(
                    "mcp",
                    44444,
                    home_override=home,
                    spawn_if_needed=True,
                )
                self.assertFalse(no_spawn["repaired"])
                self.assertEqual(spawn_count, 2)

                # 5. Background OverlayOwnerLeaseKeeper self-heals after lock file is deleted
                save_monitor_config({"capsule": {"enabled": True}}, home_override=home)
                keeper = OverlayOwnerLeaseKeeper(
                    "ide_bridge",
                    44444,
                    home_override=home,
                    spawn_if_needed=True,
                    interval_seconds=0.05,
                )
                try:
                    self.assertTrue(keeper.start())
                    first_daemon_pid = json.loads(lock_path.read_text(encoding="utf-8"))["pid"]
                    self.assertEqual(first_daemon_pid, 77003)

                    # Simulate daemon exit & lock removal
                    alive_pids.discard(77003)
                    lock_path.unlink()

                    deadline = _time.monotonic() + 2.0
                    rehealed_pid = None
                    while _time.monotonic() < deadline:
                        if lock_path.is_file():
                            data = json.loads(lock_path.read_text(encoding="utf-8"))
                            if data.get("pid") == 77004:
                                rehealed_pid = data["pid"]
                                break
                        _time.sleep(0.03)
                    self.assertEqual(rehealed_pid, 77004)
                finally:
                    keeper.stop()

                after_stop = json.loads(lock_path.read_text(encoding="utf-8"))
                self.assertNotIn(("ide_bridge", 44444), [(o["kind"], o["pid"]) for o in after_stop["owners"]])


class TestOverlayCli(unittest.TestCase):
    def test_cli_overlay_parser_and_subcommands(self) -> None:
        parser = build_parser()
        start_args = parser.parse_args(["overlay", "start", "--standalone", "--port", "28895", "--json"])
        self.assertEqual(start_args.command, "overlay")
        self.assertEqual(start_args.overlay_action, "start")
        self.assertTrue(start_args.standalone)
        self.assertEqual(start_args.port, 28895)
        self.assertTrue(start_args.json)

        auth_args = parser.parse_args(["overlay", "authorize-host", "cursor", "--json"])
        self.assertEqual(auth_args.overlay_action, "authorize-host")
        self.assertEqual(auth_args.host, "cursor")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / ".castrun"
            fake_argv = root / "cursor-argv.json"
            fake_argv.write_text("{}\n", encoding="utf-8")

            with patch.dict(
                os.environ,
                {"CASTRUN_HOME": str(home), "CASTRUN_SUBAGENT": "0", "CASTRUN_WORKER": "0"},
                clear=False,
            ):
                # status --json
                status_out = io.StringIO()
                fake_diag = {
                    "capsule_enabled": True,
                    "admin_port": 28891,
                    "daemon": {"running": False, "pid": None, "owners": [], "mounted_hosts": []},
                    "hosts": [
                        {
                            "host": "cursor",
                            "label": "Cursor",
                            "origin": "cursor",
                            "status": "port_disabled",
                            "port": None,
                            "port_file": None,
                            "argv_path": str(fake_argv),
                            "mounted": False,
                            "authorized": False,
                            "hint": "need auth",
                        }
                    ],
                }
                with (
                    patch("castrun.cli.get_overlay_diagnostics", return_value=fake_diag),
                    redirect_stdout(status_out),
                ):
                    rc_status = cli_main(["overlay", "status", "--json"])
                self.assertEqual(rc_status, 0)
                self.assertEqual(json.loads(status_out.getvalue())["admin_port"], 28891)

                # authorize-host --json
                auth_out = io.StringIO()
                real_authorize = authorize_overlay_host
                with (
                    patch(
                        "castrun.cli.authorize_overlay_host",
                        side_effect=lambda h, **kw: real_authorize(
                            h, home_override=home, argv_path_override=fake_argv
                        ),
                    ),
                    redirect_stdout(auth_out),
                ):
                    rc_auth = cli_main(["overlay", "authorize-host", "cursor", "--json"])
                self.assertEqual(rc_auth, 0)
                auth_payload = json.loads(auth_out.getvalue())
                self.assertTrue(auth_payload["ok"])
                self.assertEqual(auth_payload["host"], "cursor")
                self.assertTrue(auth_payload["patched"])

                # invalid host returns exit code 2
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc_bad = cli_main(["overlay", "authorize-host", "bad_host", "--json"])
                self.assertEqual(rc_bad, 2)
                self.assertIn("Unsupported overlay host", err_buf.getvalue())

                # start --json & stop --json
                start_out = io.StringIO()
                with (
                    patch(
                        "castrun.cli.start_overlay_daemon",
                        return_value={"ok": True, "started": True, "already_running": False, "pid": 1234, "admin_port": 28895},
                    ),
                    redirect_stdout(start_out),
                ):
                    rc_start = cli_main(["overlay", "start", "--standalone", "--port", "28895", "--json"])
                self.assertEqual(rc_start, 0)
                self.assertEqual(json.loads(start_out.getvalue())["pid"], 1234)

                stop_out = io.StringIO()
                with (
                    patch(
                        "castrun.cli.stop_overlay_daemon",
                        return_value={"ok": True, "stopped": True, "pid": 1234},
                    ),
                    redirect_stdout(stop_out),
                ):
                    rc_stop = cli_main(["overlay", "stop", "--json"])
                self.assertEqual(rc_stop, 0)
                self.assertTrue(json.loads(stop_out.getvalue())["stopped"])

                # start failure returns exit code 1
                fail_err = io.StringIO()
                with (
                    patch(
                        "castrun.cli.start_overlay_daemon",
                        return_value={"ok": False, "started": False, "already_running": False, "pid": None, "error": "node missing"},
                    ),
                    redirect_stderr(fail_err),
                ):
                    rc_fail = cli_main(["overlay", "start"])
                self.assertEqual(rc_fail, 1)
                self.assertIn("node missing", fail_err.getvalue())

                # human-readable status output
                text_out = io.StringIO()
                with (
                    patch("castrun.cli.get_overlay_diagnostics", return_value=fake_diag),
                    redirect_stdout(text_out),
                ):
                    rc_text = cli_main(["overlay", "status"])
                self.assertEqual(rc_text, 0)
                self.assertIn("Overlay 守护进程", text_out.getvalue())
                self.assertIn("cursor (Cursor)", text_out.getvalue())


if __name__ == "__main__":
    unittest.main()
