"""Comprehensive unit and end-to-end integration tests for agy-gjc-mgr."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agy_gjc_mgr.config import (
    AppPaths,
    create_slot,
    get_active_oauth,
    get_default_slot,
    has_leaked_api_key,
    load_slot,
    set_active_oauth,
    set_last_oauth_switch,
    valid_slot_name,
    write_conf_key,
)
from agy_gjc_mgr.doctor import run_doctor
from agy_gjc_mgr.gjc import (
    apply_gjc_profile,
    build_slot_env,
    inspect_gjc_config,
    parse_gjc_models_output,
)
from agy_gjc_mgr.guard import (
    AuthProbeResult,
    _is_agy_command_line,
    check_oauth_launch_guard,
    probe_agy_auth,
    run_oauth_switch,
)
from agy_gjc_mgr.quota import fetch_quota, format_countdown, parse_usage_json, render_progress_bar
from agy_gjc_mgr.skills import (
    get_skills_status,
    link_claude_to_agents,
    link_to_gjc,
    unlink_claude_from_agents,
    unlink_from_gjc,
)
from agy_gjc_mgr.tui import (
    display_width,
    load_dashboard_state,
    pad_right,
    render_snapshot,
    truncate_display,
)

SAMPLE_USAGE_JSON = json.dumps(
    {
        "conversation_id": "",
        "status": "SUCCESS",
        "response": "Gemini Models\tWeekly Limit Remaining\t98%\t2026-12-19T22:49:10Z",
        "command": {
            "name": "usage",
            "data": {
                "description": "Within each group, models share a weekly limit and a 5-hour limit.",
                "groups": [
                    {
                        "name": "Gemini Models",
                        "description": "Gemini 4 Neon, Carbon, Hydrogen",
                        "buckets": [
                            {
                                "id": "gemini-weekly",
                                "name": "Weekly Limit Remaining",
                                "window": "weekly",
                                "remaining_fraction": 0.9831,
                                "reset_time": "2026-12-19T22:49:10Z",
                            },
                            {
                                "id": "gemini-5h",
                                "name": "Five Hour Limit Remaining",
                                "window": "5h",
                                "remaining_fraction": 0.9899,
                                "reset_time": "2026-12-13T18:49:13Z",
                            },
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {
                                "id": "3p-weekly",
                                "name": "Weekly Limit Remaining",
                                "window": "weekly",
                                "remaining_fraction": 0.0,
                                "reset_time": "2026-12-15T02:33:19Z",
                            },
                            {
                                "id": "3p-5h",
                                "name": "Five Hour Limit Remaining",
                                "window": "5h",
                                "disabled": True,
                                "remaining_fraction": 1.0,
                            },
                        ],
                    },
                ],
            },
        },
    }
)

SAMPLE_GJC_MODELS_OUTPUT = """\
Canonical models
canonical                      selected                           variants  context  max-out
claude-opus-5-5                agy/claude-opus-5-5                1         200K     64K
gemini-4-neon                  agy/gemini-4-neon                  1         524K     64K

Provider models
provider  model                          context  max-out  thinking               images
agy       claude-opus-5-5                200K     64K      low,medium,high        yes
agy       gemini-4-carbon                1M       64K      low,medium,high        yes
agy       gemini-4-neon                  524K     64K      low,medium,high,xhigh  yes
oci-ocx   aistudio/gemini-4-hydrogen     1M       66K      low,medium,high,xhigh  yes
"""


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8", newline="\n")
    os.chmod(path, 0o755)


class AgyGjcMgrTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.mockbin = self.root / "mockbin"
        self.mockbin.mkdir()
        self.auth_state_file = self.root / "auth_state.txt"
        self.auth_state_file.write_text("present:alice@example.com", encoding="utf-8")
        self.capture_file = self.root / "capture.json"

        self.mock_agy = self.mockbin / "agy"
        self.mock_gjc = self.mockbin / "gjc"
        self._install_mock_binaries()

        self.paths = AppPaths(
            accounts_dir=self.root / "accounts",
            agy_data_dir=self.root / "agy_data",
            gemini_dir=self.root / "gemini",
            agents_skills_dir=self.root / "agents_skills",
            claude_skills_dir=self.root / "claude_skills",
            gjc_dir=self.root / "gjc_agent",
            agy_bin=str(self.mock_agy),
            gjc_bin=str(self.mock_gjc),
            oauth_cooldown_sec=3600,
        )
        (self.paths.agy_data_dir / "conversations").mkdir(parents=True)
        (self.paths.agy_data_dir / "brain").mkdir(parents=True)
        (self.paths.gemini_dir / "config").mkdir(parents=True)
        self.paths.gjc_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _install_mock_binaries(self) -> None:
        _write_executable(
            self.mock_agy,
            textwrap.dedent(
                f"""\
                #!/usr/bin/env python3
                import json, os, sys
                args = sys.argv[1:]
                state_path = {str(self.auth_state_file)!r}
                capture_path = {str(self.capture_file)!r}
                if args == ["--version"]:
                    print("1.5.30-mock")
                    sys.exit(0)
                if args == ["acp", "--help"]:
                    print("Usage: agy acp [flags]")
                    sys.exit(0)
                if args == ["login", "--status"]:
                    st = open(state_path).read().strip()
                    if st.startswith("present:"):
                        email = st.split(":", 1)[1]
                        print(f"Signed in as {{email}} (Google OAuth).")
                        sys.exit(0)
                    print("Not signed in.")
                    sys.exit(1)
                if args == ["logout"]:
                    open(state_path, "w").write("absent")
                    print("Signed out.")
                    sys.exit(0)
                if args and args[0] == "usage":
                    print({SAMPLE_USAGE_JSON!r})
                    sys.exit(0)
                with open(capture_path, "w") as fh:
                    json.dump({{
                        "bin": "agy",
                        "args": args,
                        "env": {{
                            "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY"),
                            "GOOGLE_GEMINI_BASE_URL": os.environ.get("GOOGLE_GEMINI_BASE_URL"),
                            "AGY_ADC_AUTH": os.environ.get("AGY_ADC_AUTH"),
                            "GOOGLE_APPLICATION_CREDENTIALS": os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"),
                            "CLOUDSDK_CONFIG": os.environ.get("CLOUDSDK_CONFIG"),
                            "GOOGLE_CLOUD_PROJECT": os.environ.get("GOOGLE_CLOUD_PROJECT"),
                            "GOOGLE_CLOUD_LOCATION": os.environ.get("GOOGLE_CLOUD_LOCATION"),
                            "AGY_ACCT_ACTIVE": os.environ.get("AGY_ACCT_ACTIVE"),
                            "AGY_ACCT_MODE": os.environ.get("AGY_ACCT_MODE"),
                        }},
                    }}, fh)
                """
            ),
        )
        _write_executable(
            self.mock_gjc,
            textwrap.dedent(
                f"""\
                #!/usr/bin/env python3
                import json, os, sys
                args = sys.argv[1:]
                capture_path = {str(self.capture_file)!r}
                if args == ["--version"]:
                    print("gjc/0.22.5-mock")
                    sys.exit(0)
                if args == ["models", "agy"]:
                    print({SAMPLE_GJC_MODELS_OUTPUT!r})
                    sys.exit(0)
                with open(capture_path, "w") as fh:
                    json.dump({{
                        "bin": "gjc",
                        "args": args,
                        "env": {{
                            "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY"),
                            "AGY_ADC_AUTH": os.environ.get("AGY_ADC_AUTH"),
                            "GOOGLE_APPLICATION_CREDENTIALS": os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"),
                            "CLOUDSDK_CONFIG": os.environ.get("CLOUDSDK_CONFIG"),
                            "GJC_AGY_MODE": os.environ.get("GJC_AGY_MODE"),
                            "GJC_AGY_PERMISSION_MODE": os.environ.get("GJC_AGY_PERMISSION_MODE"),
                            "GJC_AGY_CLI_PATH": os.environ.get("GJC_AGY_CLI_PATH"),
                            "AGY_ACCT_ACTIVE": os.environ.get("AGY_ACCT_ACTIVE"),
                            "AGY_ACCT_MODE": os.environ.get("AGY_ACCT_MODE"),
                        }},
                    }}, fh)
                """
            ),
        )

    def _run_cli(self, *cli_args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.update(
            {
                "AGY_ACCOUNTS_DIR": str(self.paths.accounts_dir),
                "AGY_DATA_DIR": str(self.paths.agy_data_dir),
                "GEMINI_DIR": str(self.paths.gemini_dir),
                "AGY_AGENTS_SKILLS_DIR": str(self.paths.agents_skills_dir),
                "CLAUDE_SKILLS_DIR": str(self.paths.claude_skills_dir),
                "GJC_CODING_AGENT_DIR": str(self.paths.gjc_dir),
                "AGY_ACCT_BIN": str(self.mock_agy),
                "GJC_BIN": str(self.mock_gjc),
                "AGY_OAUTH_COOLDOWN_SEC": "3600",
            }
        )
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "bin" / "agy-gjc-mgr"), *cli_args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    # 1. Slot CRUD & agy-acct compatibility
    def test_slot_crud_and_name_validation(self) -> None:
        self.assertFalse(valid_slot_name("switch")[0])
        self.assertFalse(valid_slot_name("gjc")[0])
        self.assertFalse(valid_slot_name("-bad")[0])
        self.assertTrue(valid_slot_name("personal_1.a-b")[0])

        res = self._run_cli("add", "oa1", "--mode", "oauth", "--email", "alice@example.com")
        self.assertEqual(res.returncode, 0, res.stderr)
        res = self._run_cli("add", "api1", "--mode", "api", "--key-file", "--model", "Gemini 4 Neon")
        self.assertEqual(res.returncode, 0, res.stderr)
        res = self._run_cli("add", "adc1", "--mode", "adc", "--project", "demo-proj", "--location", "global")
        self.assertEqual(res.returncode, 0, res.stderr)

        slot_api = load_slot(self.paths, "api1")
        assert slot_api is not None
        settings = json.loads(slot_api.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(settings["modelProvider"], "gemini")
        self.assertEqual(settings["model"], "Gemini 4 Neon")

        self.assertEqual(self._run_cli("default", "oa1").returncode, 0)
        self.assertEqual(get_default_slot(self.paths), "oa1")

        ls_res = self._run_cli("list", "--json")
        self.assertEqual(ls_res.returncode, 0)
        data = json.loads(ls_res.stdout)
        names = [s["name"] for s in data["slots"]]
        self.assertEqual(names, ["adc1", "api1", "oa1"])

        rm_res = self._run_cli("rm", "api1", "--yes")
        self.assertEqual(rm_res.returncode, 0)
        self.assertIsNone(load_slot(self.paths, "api1"))
        self.assertTrue((self.paths.agy_data_dir / "conversations").is_dir())

    # 2. 4-layer Anti-Ban Guards
    def test_anti_ban_guards_and_email_mismatch(self) -> None:
        oa1 = create_slot(self.paths, "oa1", "oauth", account_email="alice@example.com")
        oa2 = create_slot(self.paths, "oa2", "oauth", account_email="bob@example.com")
        set_active_oauth(self.paths, "oa1")

        # Command-line process matcher checks
        self.assertTrue(_is_agy_command_line("/home/u/.local/bin/agy acp --process-per-session"))
        self.assertTrue(_is_agy_command_line("agy --model neon"))
        self.assertFalse(_is_agy_command_line("python3 /home/u/.local/bin/agy-gjc-mgr switch oa2"))
        self.assertFalse(_is_agy_command_line("bash /usr/local/bin/agy-acct status"))

        # Probe official agy login --status
        probe = probe_agy_auth(self.paths)
        self.assertEqual(probe.status, "present")
        self.assertEqual(probe.email, "alice@example.com")

        # Guard 1: running process blocks switch
        with mock.patch("agy_gjc_mgr.guard.list_running_agy_procs", return_value=["PID 9999: agy acp"]):
            sw = run_oauth_switch(self.paths, oa2, force=False)
            self.assertFalse(sw.ok)
            self.assertEqual(sw.blocked_reason, "running_processes")

        # Guard 2: still logged in blocks switch
        with mock.patch("agy_gjc_mgr.guard.list_running_agy_procs", return_value=[]):
            sw = run_oauth_switch(self.paths, oa2, force=False)
            self.assertFalse(sw.ok)
            self.assertEqual(sw.blocked_reason, "logged_in")

            # After official logout, switch succeeds
            self.auth_state_file.write_text("absent", encoding="utf-8")
            sw_ok = run_oauth_switch(self.paths, oa2, force=False, now_ts=1_700_000_000)
            self.assertTrue(sw_ok.ok)
            self.assertEqual(get_active_oauth(self.paths), "oa2")

            # Guard 3: rapid switch back within cooldown blocked non-interactively
            sw_cd = run_oauth_switch(self.paths, oa1, force=False, interactive=False, now_ts=1_700_000_120)
            self.assertFalse(sw_cd.ok)
            self.assertEqual(sw_cd.blocked_reason, "cooldown")

            # --force overrides cooldown
            sw_force = run_oauth_switch(self.paths, oa1, force=True, now_ts=1_700_000_120)
            self.assertTrue(sw_force.ok)
            self.assertEqual(get_active_oauth(self.paths), "oa1")

        # Guard 4: ACCOUNT_EMAIL mismatch blocks launch on oa1 if signed in as bob@example.com
        self.auth_state_file.write_text("present:bob@example.com", encoding="utf-8")
        errs = check_oauth_launch_guard(self.paths, oa1)
        self.assertTrue(any("계정 불일치 차단" in e for e in errs))

        # Inactive oauth slot blocked on gjc launch
        res = self._run_cli("gjc", "oa2")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("안전 차단", res.stderr)

    # 3. Launch environment isolation (agy & gjc across oauth/api/adc)
    def test_launch_env_isolation_agy_and_gjc(self) -> None:
        oa1 = create_slot(
            self.paths,
            "oa1",
            "oauth",
            account_email="alice@example.com",
            gjc_model="agy/gemini-4-neon:high",
        )
        set_active_oauth(self.paths, "oa1")

        # Launch gjc with oauth slot + pass-through args
        res = self._run_cli(
            "gjc",
            "oa1",
            "--agy-mode",
            "agent",
            "--permission-mode",
            "deny",
            "--",
            "-p",
            "hello",
            extra_env={"GEMINI_API_KEY": "SHOULD_BE_CLEARED"},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        cap = json.loads(self.capture_file.read_text(encoding="utf-8"))
        self.assertEqual(cap["bin"], "gjc")
        self.assertIsNone(cap["env"]["GEMINI_API_KEY"])
        self.assertEqual(cap["env"]["GJC_AGY_MODE"], "agent")
        self.assertEqual(cap["env"]["GJC_AGY_PERMISSION_MODE"], "deny")
        self.assertEqual(cap["env"]["AGY_ACCT_ACTIVE"], "oa1")
        self.assertIn("--model=agy/gemini-4-neon:high", cap["args"])
        self.assertEqual(cap["args"][-2:], ["-p", "hello"])

        # API mode + --via-acp-shim creates silent chmod-700 wrapper
        api_slot = create_slot(self.paths, "work-api", "api", key_source="file", base_url="https://api.example.invalid")
        api_slot.api_key_path.write_text("TEST_KEY_12345\n", encoding="utf-8")
        os.chmod(api_slot.api_key_path, 0o600)

        env_api, _, _ = build_slot_env(self.paths, api_slot, for_gjc=True, via_acp_shim=True)
        self.assertEqual(env_api["GEMINI_API_KEY"], "TEST_KEY_12345")
        shim_path = Path(env_api["GJC_AGY_CLI_PATH"])
        self.assertTrue(shim_path.is_file())
        self.assertEqual(stat.S_IMODE(shim_path.stat().st_mode), 0o700)
        shim_body = shim_path.read_text(encoding="utf-8")
        self.assertIn("--settings", shim_body)
        self.assertNotIn("echo", shim_body)

        # ADC mode launch
        adc_slot = create_slot(self.paths, "corp", "adc", gcp_project="gcp-p", gcp_location="global")
        adc_slot.resolved_adc_file.write_text('{"type":"authorized_user"}\n', encoding="utf-8")
        res_adc = self._run_cli("agy", "corp", "--model", "gemini-4-neon")
        self.assertEqual(res_adc.returncode, 0, res_adc.stderr)
        cap_adc = json.loads(self.capture_file.read_text(encoding="utf-8"))
        self.assertEqual(cap_adc["bin"], "agy")
        self.assertEqual(cap_adc["env"]["AGY_ADC_AUTH"], "true")
        self.assertEqual(cap_adc["env"]["GOOGLE_CLOUD_PROJECT"], "gcp-p")
        self.assertIsNone(cap_adc["env"]["GEMINI_API_KEY"])

    # 4. Quota JSON parser & countdown formatting
    def test_quota_parsing_and_formatting(self) -> None:
        rep = parse_usage_json(SAMPLE_USAGE_JSON, slot_name="oa1", mode="oauth")
        self.assertTrue(rep.ok)
        self.assertEqual(len(rep.groups), 2)
        self.assertEqual(rep.groups[0].buckets[0].percent, 98)
        self.assertEqual(rep.groups[1].buckets[0].percent, 0)
        self.assertTrue(rep.groups[1].buckets[1].disabled)
        self.assertIn("disabled", render_progress_bar(1.0, width=16, disabled=True))
        self.assertIn("98%", render_progress_bar(0.9831, width=16, disabled=False))
        from datetime import datetime, timezone

        now = datetime(2026, 12, 13, 14, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(format_countdown("2026-12-19T22:49:10Z", now=now), "6d 8h")
        self.assertEqual(format_countdown("2026-12-13T18:49:13Z", now=now), "4h 49m")

        # API mode quota returns friendly note without invoking agy usage
        create_slot(self.paths, "api-q", "api")
        q_api = fetch_quota(self.paths, slot_name="api-q")
        self.assertTrue(q_api.ok)
        self.assertEqual(q_api.mode, "api")
        self.assertIn("Gemini API Key", q_api.note)

    # 5. GJC models parser & safe models.yml profile management
    def test_gjc_models_and_safe_profile_apply(self) -> None:
        models = parse_gjc_models_output(SAMPLE_GJC_MODELS_OUTPUT)
        agy_models = [m for m in models if m.provider == "agy"]
        self.assertEqual(len(agy_models), 3)
        self.assertEqual(agy_models[2].selector, "agy/gemini-4-neon")
        self.assertEqual(agy_models[2].thinking, "low,medium,high,xhigh")

        # Prepare config.yml & models.yml containing sensitive provider key
        self.paths.gjc_config_file.write_text(
            "modelProfile:\n  default: existing-profile\nmodelRoles:\n  default: agy/gemini-4-neon:high\n",
            encoding="utf-8",
        )
        self.paths.gjc_models_file.write_text(
            "providers:\n  secret-prov:\n    apiKey: SUPER_SECRET_TOKEN_999\n    baseUrl: https://example.invalid\n",
            encoding="utf-8",
        )

        # inspect_gjc_config must NEVER expose apiKey/providers
        inspected = inspect_gjc_config(self.paths)
        self.assertNotIn("SUPER_SECRET_TOKEN_999", json.dumps(inspected))
        self.assertEqual(inspected["default_profile"], "existing-profile")

        # apply_gjc_profile preserves existing providers, creates backup, does NOT touch config.yml
        cfg_before = self.paths.gjc_config_file.read_text(encoding="utf-8")
        ok, msg = apply_gjc_profile(self.paths, "agy-gemini-only")
        self.assertTrue(ok, msg)
        self.assertEqual(self.paths.gjc_config_file.read_text(encoding="utf-8"), cfg_before)
        models_after = self.paths.gjc_models_file.read_text(encoding="utf-8")
        self.assertIn("SUPER_SECRET_TOKEN_999", models_after)
        self.assertIn("agy-gemini-only", models_after)
        backups = list(self.paths.gjc_dir.glob("models.yml.bak.*"))
        self.assertEqual(len(backups), 1)

    # 6. Unified skills sharing & native collision protection
    def test_skills_sharing_and_collision_protection(self) -> None:
        (self.paths.claude_skills_dir / "direct-skill").mkdir(parents=True)
        (self.paths.claude_skills_dir / "direct-skill" / "SKILL.md").write_text("---\nname: direct\n---\n", encoding="utf-8")
        (self.paths.claude_skills_dir / "collision").mkdir(parents=True)
        (self.paths.claude_skills_dir / "collision" / "SKILL.md").write_text("claude\n", encoding="utf-8")
        (self.paths.claude_skills_dir / "synced" / "b1" / "synced-skill").mkdir(parents=True)
        (self.paths.claude_skills_dir / "synced" / "b1" / "synced-skill" / "SKILL.md").write_text("synced\n", encoding="utf-8")

        (self.paths.agents_skills_dir / "collision").mkdir(parents=True)
        (self.paths.agents_skills_dir / "collision" / "SKILL.md").write_text("native\n", encoding="utf-8")

        linked, skipped, _ = link_claude_to_agents(self.paths, include_synced=True)
        self.assertEqual(linked, 2)
        self.assertEqual(skipped, 1)
        self.assertTrue((self.paths.agents_skills_dir / "direct-skill").is_symlink())
        self.assertTrue((self.paths.agents_skills_dir / "synced-skill").is_symlink())
        self.assertFalse((self.paths.agents_skills_dir / "collision").is_symlink())

        # Link agents -> gjc while protecting native gjc skill
        (self.paths.gjc_skills_dir / "collision").mkdir(parents=True)
        (self.paths.gjc_skills_dir / "collision" / "SKILL.md").write_text("gjc-native\n", encoding="utf-8")
        g_linked, g_skipped, _ = link_to_gjc(self.paths, source="agents")
        self.assertEqual(g_linked, 2)
        self.assertEqual(g_skipped, 1)
        self.assertFalse((self.paths.gjc_skills_dir / "collision").is_symlink())

        st = get_skills_status(self.paths)
        assert st.gjc_dir is not None
        self.assertEqual(st.gjc_dir.skill_count, 3)

        removed, _ = unlink_from_gjc(self.paths)
        self.assertEqual(removed, 2)
        self.assertTrue((self.paths.gjc_skills_dir / "collision" / "SKILL.md").is_file())

        c_removed, _ = unlink_claude_from_agents(self.paths)
        self.assertEqual(c_removed, 2)
        self.assertTrue((self.paths.agents_skills_dir / "collision" / "SKILL.md").is_file())

    # 7. Doctor diagnostics & secret hygiene
    def test_doctor_and_secret_hygiene(self) -> None:
        s = create_slot(self.paths, "bad-api", "api")
        write_conf_key(s.conf_path, "LEAK", "AIzaSyD1234567890abcdefghijkLMNOPQRST")
        s.api_key_path.write_text("secret\n", encoding="utf-8")
        os.chmod(s.api_key_path, 0o644)
        self.assertTrue(has_leaked_api_key(s.conf_path))

        doc = run_doctor(self.paths)
        self.assertEqual(doc.fail_count, 0)
        hygiene_msgs = [c.message for c in doc.checks if c.category == "hygiene"]
        self.assertTrue(any("시크릿 위생 경고" in m for m in hygiene_msgs))
        self.assertTrue(any("권한 경고" in m for m in hygiene_msgs))

    # 8. TUI snapshot & CJK width helpers
    def test_tui_snapshot_and_cjk_widths(self) -> None:
        self.assertEqual(display_width("한글"), 4)
        self.assertEqual(display_width("abc한글"), 7)
        self.assertEqual(display_width(pad_right("한글테스트", 12)), 12)
        self.assertLessEqual(display_width(truncate_display("가나다라마바사", 7)), 7)

        create_slot(self.paths, "main", "oauth", account_email="alice@example.com")
        set_active_oauth(self.paths, "main")
        state = load_dashboard_state(self.paths)
        snap = render_snapshot(state, width=90)
        self.assertIn("agy-gjc-mgr", snap)
        self.assertIn("Anti-Ban Shield ON", snap)
        self.assertIn("Gemini Models", snap)
        self.assertIn("agy/gemini-4-neon", snap)
        # Every line in the box must have identical display width (90)
        for line in snap.splitlines():
            self.assertEqual(display_width(line), 90, f"Misaligned line: {line!r}")


if __name__ == "__main__":
    unittest.main()
