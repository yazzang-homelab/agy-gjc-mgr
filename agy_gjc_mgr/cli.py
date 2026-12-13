"""CLI entrypoint for agy-gjc-mgr (and short alias agm)."""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict
from typing import Sequence

from . import __version__
from .config import (
    AppPaths,
    Slot,
    atomic_write_text,
    create_slot,
    ensure_api_settings_provider,
    ensure_dir,
    get_active_oauth,
    get_default_slot,
    is_valid_env_name,
    is_windows,
    list_slots,
    load_slot,
    remove_slot,
    set_active_oauth,
    set_default_slot,
    touch_last_used,
    valid_slot_name,
    write_conf_key,
)
from .doctor import run_doctor
from .gjc import (
    GJC_AGY_PRESETS,
    apply_gjc_profile,
    build_slot_env,
    discover_gjc_agy_models,
    inspect_gjc_config,
    render_interactive_model_cmds,
    render_profile_yaml,
)
from .guard import (
    check_oauth_launch_guard,
    list_running_agy_procs,
    probe_agy_auth,
    run_oauth_switch,
    run_official_logout,
)
from .quota import fetch_quota, format_countdown, render_progress_bar
from .skills import (
    get_skills_status,
    link_claude_to_agents,
    link_to_gjc,
    unlink_claude_from_agents,
    unlink_from_gjc,
)
from .tui import LaunchRequest, load_dashboard_state, render_snapshot, run_tui, slot_auth_summary


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


def _prompt_yes_no(prompt_msg: str) -> bool:
    try:
        ans = input(prompt_msg).strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


def _prompt_secret(prompt_msg: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt_msg).strip()
    try:
        return sys.stdin.readline().strip()
    except Exception:
        return ""


def _exec_process(binary: str, args: list[str], env: dict[str, str]) -> int:
    resolved = shutil.which(binary, path=env.get("PATH"))
    target = resolved or binary
    if not is_windows():
        try:
            os.execvpe(target, [target, *args], env)
        except OSError as exc:
            _err(f"실행 실패 ({target}): {exc}")
            return 127
    try:
        proc = subprocess.run([target, *args], env=env, check=False)
        return proc.returncode
    except OSError as exc:
        _err(f"실행 실패 ({target}): {exc}")
        return 127


def _print_help() -> None:
    print(
        f"""agy-gjc-mgr v{__version__} (단축: agm) — Google Antigravity CLI (agy) & Gajae-Code (gjc) Anti-Ban 통합 관리 도구

사용법:
  agy-gjc-mgr                         인터랙티브 TUI 대시보드 실행 (비대화형이면 스냅샷 출력)
  agy-gjc-mgr tui [--snapshot] [--tab slots|gjc|doctor]
  agy-gjc-mgr gjc [slot] [--agy-mode bridge|agent] [--permission-mode allow|deny]
                  [--model <m>] [--mpreset <p>] [--via-acp-shim] [-- <gjc-args...>]
  agy-gjc-mgr agy [slot] [agy-args...]
  agy-gjc-mgr <slot> [agy-args...]    (agy-acct 호환 단축 실행)

슬롯 · 인증 · Anti-Ban 가드:
  list | ls [--json]                  슬롯 목록 조회
  status [--json]                     슬롯/인증/프로세스 요약
  usage [slot] [--json]               공식 agy usage --json 쿼터 조회
  add <name> [--mode oauth|api|adc] [options]
  login <name> [--no-browser]         슬롯 로그인 (api 키 / adc gcloud / oauth agy login)
  logout [--force]                    공식 agy logout 안전 실행
  switch <name> [--force]             OAuth 3중 Anti-Ban 안전 전환
  mark-oauth <name> [--email <addr>]  현재 로그인된 OAuth 슬롯/이메일 동기화
  rm | remove <name> [--yes]          슬롯 설정 삭제 (공유 세션·Keyring 유지)
  default [name|clear]                기본 슬롯 조회/설정/해제

GJC 하네스 · 스킬 · 진단:
  gjc-models [slot] [--json]          gjc models agy 라이브 모델 조회
  gjc-profile show|presets|preview <p>|apply <p> [--profile-name <n>] [--dry-run]
  skills status|link-claude [--include-synced]|unlink-claude|link-gjc [--from agents|claude]|unlink-gjc
  doctor [--json]                     바이너리·ACP·인증 정합성·시크릿 위생 진단
  prompt | which | completion bash|zsh|powershell | --version | --help
"""
    )


def _resolve_slot_for_launch(paths: AppPaths, slot_name: str | None, *, allow_none_for_gjc: bool = False) -> Slot | None:
    if slot_name:
        slot = load_slot(paths, slot_name)
        if slot is None:
            _err(f"등록되지 않은 계정 슬롯: {slot_name}")
            _err(f"먼저 생성하세요: agy-gjc-mgr add {slot_name} --mode <oauth|api|adc>")
            raise SystemExit(1)
        return slot
    def_name = get_default_slot(paths)
    if def_name:
        s = load_slot(paths, def_name)
        if s is not None:
            return s
    act = get_active_oauth(paths)
    if act:
        s = load_slot(paths, act)
        if s is not None:
            return s
    slots = list_slots(paths)
    if len(slots) == 1:
        return slots[0]
    if allow_none_for_gjc and not slots:
        return None
    _err("실행할 슬롯을 지정하거나 기본 슬롯을 설정하세요: agy-gjc-mgr default <slot>")
    raise SystemExit(1)


def _cmd_launch_agy(paths: AppPaths, slot_name: str | None, agy_args: list[str]) -> int:
    slot = _resolve_slot_for_launch(paths, slot_name)
    assert slot is not None
    if slot.mode == "oauth":
        active = get_active_oauth(paths)
        if not active:
            set_active_oauth(paths, slot.name)
        errs = check_oauth_launch_guard(paths, slot)
        if errs:
            for e in errs:
                _err(e)
            return 1

    try:
        env, extra_args, warnings = build_slot_env(paths, slot, for_gjc=False, user_args=agy_args)
    except ValueError as exc:
        _err(str(exc))
        return 1

    for w in warnings:
        _err(f"⚠ {w}")
    touch_last_used(slot)
    _err(f"▶ agy 실행: 슬롯 '{slot.name}' [{slot.mode}] (공유 세션: {paths.agy_data_dir})")
    return _exec_process(paths.agy_bin, [*extra_args, *agy_args], env)


def _cmd_launch_gjc(paths: AppPaths, args: list[str]) -> int:
    slot_name: str | None = None
    agy_mode = "bridge"
    perm_mode: str | None = None
    model_override = ""
    mpreset_override = ""
    via_acp_shim = False
    pass_args: list[str] = []

    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            pass_args.extend(args[i + 1 :])
            break
        elif tok == "--agy-mode" and i + 1 < len(args):
            agy_mode = args[i + 1]
            i += 2
        elif tok.startswith("--agy-mode="):
            agy_mode = tok.split("=", 1)[1]
            i += 1
        elif tok == "--permission-mode" and i + 1 < len(args):
            perm_mode = args[i + 1]
            i += 2
        elif tok.startswith("--permission-mode="):
            perm_mode = tok.split("=", 1)[1]
            i += 1
        elif tok == "--model" and i + 1 < len(args):
            model_override = args[i + 1]
            i += 2
        elif tok.startswith("--model="):
            model_override = tok.split("=", 1)[1]
            i += 1
        elif tok == "--mpreset" and i + 1 < len(args):
            mpreset_override = args[i + 1]
            i += 2
        elif tok.startswith("--mpreset="):
            mpreset_override = tok.split("=", 1)[1]
            i += 1
        elif tok == "--via-acp-shim":
            via_acp_shim = True
            i += 1
        elif not tok.startswith("-") and slot_name is None and load_slot(paths, tok) is not None:
            slot_name = tok
            i += 1
        else:
            pass_args.extend(args[i:])
            break

    slot = _resolve_slot_for_launch(paths, slot_name, allow_none_for_gjc=True)
    if slot is None:
        env = dict(os.environ)
        env["GJC_AGY_MODE"] = agy_mode
        if perm_mode:
            env["GJC_AGY_PERMISSION_MODE"] = perm_mode
        extra: list[str] = []
        if model_override:
            extra.append(f"--model={model_override}")
        if mpreset_override:
            extra.append(f"--mpreset={mpreset_override}")
        _err(f"▶ gjc 실행 (슬롯 미등록 — 현재 agy 세션 사용, GJC_AGY_MODE={agy_mode})")
        return _exec_process(paths.gjc_bin, [*extra, *pass_args], env)

    if slot.mode == "oauth":
        active = get_active_oauth(paths)
        if not active:
            set_active_oauth(paths, slot.name)
        errs = check_oauth_launch_guard(paths, slot)
        if errs:
            for e in errs:
                _err(e)
            return 1

    try:
        env, extra_args, warnings = build_slot_env(
            paths,
            slot,
            for_gjc=True,
            agy_mode=agy_mode,
            permission_mode=perm_mode,
            via_acp_shim=via_acp_shim,
            model_override=model_override,
            mpreset_override=mpreset_override,
            user_args=pass_args,
        )
    except ValueError as exc:
        _err(str(exc))
        return 1

    for w in warnings:
        _err(f"⚠ {w}")
    touch_last_used(slot)
    _err(
        f"▶ gjc 실행: 슬롯 '{slot.name}' [{slot.mode}] "
        f"(GJC_AGY_MODE={env.get('GJC_AGY_MODE', 'bridge')})"
    )
    return _exec_process(paths.gjc_bin, [*extra_args, *pass_args], env)


def _cmd_list_or_status(paths: AppPaths, args: list[str], *, detailed: bool) -> int:
    as_json = "--json" in args
    slots = list_slots(paths)
    def_slot = get_default_slot(paths)
    act_oauth = get_active_oauth(paths)
    probe = probe_agy_auth(paths)
    procs = list_running_agy_procs(paths) if detailed else []

    if as_json:
        payload = {
            "default_slot": def_slot,
            "active_oauth": act_oauth,
            "auth_probe": asdict(probe),
            "running_procs": procs,
            "slots": [
                {
                    "name": s.name,
                    "mode": s.mode,
                    "account_email": s.account_email,
                    "auth": slot_auth_summary(s, act_oauth, probe),
                    "last_used": s.last_used,
                    "default": s.name == def_slot,
                    "active_oauth": s.mode == "oauth" and s.name == act_oauth,
                    "gjc_model": s.gjc_model,
                    "gjc_mpreset": s.gjc_mpreset,
                    "path": str(s.path),
                }
                for s in slots
            ],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if not slots:
        print("(등록된 슬롯 없음 — 'agy-gjc-mgr add <name> --mode oauth|api|adc' 로 추가)")
    else:
        print(f"{'ACCOUNT':<16} {'MODE':<6} {'AUTH / EMAIL':<28} {'LAST-USED':<12} FLAGS")
        print(f"{'-------':<16} {'----':<6} {'------------':<28} {'---------':<12} -----")
        for s in slots:
            flags: list[str] = []
            if s.name == def_slot:
                flags.append("★기본")
            if s.mode == "oauth" and s.name == act_oauth:
                flags.append("●활성OAuth")
            auth_s = slot_auth_summary(s, act_oauth, probe)
            print(f"{s.name:<16} {s.mode:<6} {auth_s:<28} {(s.last_used or '-'):<12} {','.join(flags) or '-'}")
    if detailed:
        who = f"{probe.email} ({probe.provider or 'OAuth'})" if probe.email else probe.status
        print(f"\n공유 세션: {paths.agy_data_dir} | agy 인증: {who} ({probe.source}) | 실행 프로세스: {len(procs)}개")
    return 0


def _cmd_usage(paths: AppPaths, args: list[str]) -> int:
    as_json = False
    target: str | None = None
    for a in args:
        if a == "--json":
            as_json = True
        elif not a.startswith("-") and target is None:
            target = a
        else:
            _err(f"사용법: agy-gjc-mgr usage [slot] [--json] (알 수 없는 인자: {a})")
            return 1

    rep = fetch_quota(paths, slot_name=target)
    if as_json:
        print(json.dumps(asdict(rep), indent=2, ensure_ascii=False))
        return 0 if rep.ok else 1

    if not rep.ok:
        _err(rep.error or "usage 조회 실패")
        return 1
    if rep.note and not rep.groups:
        print(rep.note)
        return 0

    title = f"agy 쿼터 현황 ({rep.slot_name or '현재 세션'} / {rep.mode})"
    print(title)
    print("-" * len(title))
    for grp in rep.groups:
        print(f"\n[{grp.name}]")
        for b in grp.buckets:
            bar = render_progress_bar(b.remaining_fraction, width=20, disabled=b.disabled)
            cd = format_countdown(b.reset_time) if b.reset_time else "-"
            print(f"  {b.window or b.id:<8} {bar}  reset: {cd}")
    return 0


def _cmd_add(paths: AppPaths, args: list[str]) -> int:
    if not args:
        _err("사용법: agy-gjc-mgr add <name> --mode <oauth|api|adc> [options]")
        return 1
    name = args[0]
    ok, msg = valid_slot_name(name)
    if not ok:
        _err(msg)
        return 1

    mode = ""
    label = ""
    email = ""
    key_source = ""
    key_env = ""
    base_url = ""
    gcp_project = ""
    gcp_location = ""
    model = ""
    theme = ""
    gjc_model = ""
    gjc_mpreset = ""
    gjc_agy_mode = ""

    i = 1
    while i < len(args):
        tok = args[i]
        if tok == "--mode" and i + 1 < len(args):
            mode = args[i + 1]
            i += 2
        elif tok == "--label" and i + 1 < len(args):
            label = args[i + 1]
            i += 2
        elif tok == "--email" and i + 1 < len(args):
            email = args[i + 1]
            i += 2
        elif tok == "--key-env" and i + 1 < len(args):
            key_env = args[i + 1]
            key_source = "env"
            i += 2
        elif tok == "--key-file":
            key_source = "file"
            i += 1
        elif tok == "--base-url" and i + 1 < len(args):
            base_url = args[i + 1]
            i += 2
        elif tok == "--project" and i + 1 < len(args):
            gcp_project = args[i + 1]
            i += 2
        elif tok == "--location" and i + 1 < len(args):
            gcp_location = args[i + 1]
            i += 2
        elif tok == "--model" and i + 1 < len(args):
            model = args[i + 1]
            i += 2
        elif tok == "--theme" and i + 1 < len(args):
            theme = args[i + 1]
            i += 2
        elif tok == "--gjc-model" and i + 1 < len(args):
            gjc_model = args[i + 1]
            i += 2
        elif tok == "--gjc-mpreset" and i + 1 < len(args):
            gjc_mpreset = args[i + 1]
            i += 2
        elif tok == "--gjc-agy-mode" and i + 1 < len(args):
            gjc_agy_mode = args[i + 1]
            i += 2
        else:
            _err(f"알 수 없는 옵션: {tok}")
            return 1

    if not mode:
        if not sys.stdin.isatty():
            _err("비대화형 실행에서는 --mode <oauth|api|adc> 를 지정하세요.")
            return 1
        print("인증 모드를 선택하세요: 1) oauth  2) api  3) adc")
        sel = input("선택 [1-3]: ").strip().lower()
        mode = {"1": "oauth", "oauth": "oauth", "2": "api", "api": "api", "3": "adc", "adc": "adc"}.get(sel, "")
        if not mode:
            _err("잘못된 선택입니다.")
            return 1

    if mode == "api" and not key_source:
        key_source = "file"

    try:
        slot = create_slot(
            paths,
            name,
            mode,
            label=label,
            account_email=email,
            key_source=key_source or "file",
            key_env=key_env,
            base_url=base_url,
            gcp_project=gcp_project,
            gcp_location=gcp_location,
            model=model,
            theme=theme,
            gjc_model=gjc_model,
            gjc_mpreset=gjc_mpreset,
            gjc_agy_mode=gjc_agy_mode,
        )
    except (ValueError, FileExistsError) as exc:
        _err(str(exc))
        return 1

    print(f"슬롯 생성됨: {slot.name} [{slot.mode}] ({slot.path})")
    if mode == "api":
        if slot.key_source == "file":
            print(f"API 키 등록: agy-gjc-mgr login {slot.name}")
        else:
            print(f"환경변수 설정 후 실행: export {slot.key_env}=\"...\"")
    elif mode == "adc":
        print(f"GCP ADC 로그인: agy-gjc-mgr login {slot.name}")
    else:
        probe = probe_agy_auth(paths)
        if not get_active_oauth(paths) and probe.status == "present":
            print(f"현재 로그인된 agy 세션을 이 슬롯에 연결하려면: agy-gjc-mgr mark-oauth {slot.name}")
        else:
            print(f"로그인: agy-gjc-mgr login {slot.name}")
    return 0


def _cmd_login(paths: AppPaths, args: list[str]) -> int:
    if not args:
        _err("사용법: agy-gjc-mgr login <name> [--no-browser]")
        return 1
    name = args[0]
    no_browser = "--no-browser" in args[1:]
    slot = load_slot(paths, name)
    if slot is None:
        _err(f"등록되지 않은 슬롯: {name}")
        return 1

    if slot.mode == "api":
        if slot.key_source == "env":
            print(f"'{slot.name}' 은 환경변수({slot.key_env}) 참조 모드입니다.")
            if sys.stdin.isatty() and _prompt_yes_no("파일 저장 모드(api.key, chmod 600)로 전환할까요? [y/N] "):
                write_conf_key(slot.conf_path, "KEY_SOURCE", "file")
            else:
                print(f"export {slot.key_env}=\"...\" 후 실행하세요.")
                return 0
        kval = _prompt_secret("Gemini API Key 입력 (화면 미표시): ")
        if not kval:
            _err("빈 키는 저장할 수 없습니다.")
            return 1
        atomic_write_text(slot.api_key_path, kval + "\n", mode=0o600)
        ensure_api_settings_provider(slot.settings_path)
        print(f"API 키 저장 완료 (chmod 600): {slot.api_key_path}")
        return 0

    if slot.mode == "adc":
        if not shutil.which("gcloud"):
            _err("gcloud CLI 를 찾을 수 없습니다.")
            return 1
        ensure_dir(slot.gcloud_dir, 0o700)
        env = dict(os.environ)
        env["CLOUDSDK_CONFIG"] = str(slot.gcloud_dir)
        cmd = ["gcloud", "auth", "application-default", "login"]
        if slot.gcp_project:
            cmd.extend(["--project", slot.gcp_project])
        proc = subprocess.run(cmd, env=env, check=False)
        return proc.returncode

    # oauth mode
    active = get_active_oauth(paths)
    if active and active != slot.name:
        _err(f"안전 차단: 현재 활성 OAuth 슬롯은 '{active}' 입니다. 먼저 'agy-gjc-mgr switch {slot.name}' 를 실행하세요.")
        return 1
    if not active:
        set_active_oauth(paths, slot.name)
    login_args = ["login"]
    if no_browser:
        login_args.append("--no-browser")
    proc = subprocess.run([paths.agy_bin, *login_args], check=False)
    if proc.returncode == 0:
        probe = probe_agy_auth(paths)
        if probe.status == "present" and probe.email:
            write_conf_key(slot.conf_path, "ACCOUNT_EMAIL", probe.email)
            print(f"OAuth 계정 메타데이터 동기화됨: {slot.name} ↔ {probe.email}")
    return proc.returncode


def _cmd_logout(paths: AppPaths, args: list[str]) -> int:
    force = "--force" in args
    ok, msgs = run_official_logout(paths, force=force)
    for m in msgs:
        print(m if ok else m, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def _cmd_switch(paths: AppPaths, args: list[str]) -> int:
    force = False
    target = ""
    for a in args:
        if a == "--force":
            force = True
        elif not a.startswith("-") and not target:
            target = a
        else:
            _err(f"사용법: agy-gjc-mgr switch <name> [--force]")
            return 1
    if not target:
        _err("사용법: agy-gjc-mgr switch <name> [--force]")
        return 1
    slot = load_slot(paths, target)
    if slot is None:
        _err(f"등록되지 않은 슬롯: {target}")
        return 1

    interactive = sys.stdin.isatty()
    res = run_oauth_switch(
        paths,
        slot,
        force=force,
        interactive=interactive,
        confirm_fn=_prompt_yes_no if interactive else None,
        logout_confirm_fn=_prompt_yes_no if interactive else None,
    )
    for w in res.warnings:
        _err(w)
    for m in res.messages:
        print(m, file=sys.stdout if res.ok else sys.stderr)
    return 0 if res.ok else 1


def _cmd_mark_oauth(paths: AppPaths, args: list[str]) -> int:
    if not args:
        _err("사용법: agy-gjc-mgr mark-oauth <name> [--email <addr>]")
        return 1
    name = args[0]
    email_override = ""
    i = 1
    while i < len(args):
        if args[i] == "--email" and i + 1 < len(args):
            email_override = args[i + 1].strip()
            i += 2
        else:
            _err(f"알 수 없는 옵션: {args[i]}")
            return 1
    slot = load_slot(paths, name)
    if slot is None:
        _err(f"등록되지 않은 슬롯: {name}")
        return 1
    if slot.mode != "oauth":
        _err(f"'{name}' 은 oauth 모드가 아닙니다 (현재: {slot.mode}).")
        return 1
    set_active_oauth(paths, name)
    if email_override:
        write_conf_key(slot.conf_path, "ACCOUNT_EMAIL", email_override)
        print(f"활성 OAuth 슬롯 및 이메일 기록됨: {name} ({email_override})")
    else:
        probe = probe_agy_auth(paths)
        if probe.status == "present" and probe.email:
            write_conf_key(slot.conf_path, "ACCOUNT_EMAIL", probe.email)
            print(f"활성 OAuth 슬롯 기록 및 이메일 자동 동기화됨: {name} ({probe.email})")
        else:
            print(f"활성 OAuth 슬롯 기록됨: {name}")
    return 0


def _cmd_rm(paths: AppPaths, args: list[str]) -> int:
    yes = False
    name = ""
    for a in args:
        if a in ("--yes", "-y"):
            yes = True
        elif not a.startswith("-") and not name:
            name = a
    if not name:
        _err("사용법: agy-gjc-mgr rm <name> [--yes]")
        return 1
    if load_slot(paths, name) is None:
        _err(f"등록되지 않은 슬롯: {name}")
        return 1
    if not yes:
        if not _prompt_yes_no(f'슬롯 "{name}" 설정을 삭제합니다 (공유 세션·Keyring 유지). 계속? [y/N] '):
            print("취소됨.")
            return 0
    remove_slot(paths, name)
    print(f"삭제됨: {name}")
    return 0


def _cmd_default(paths: AppPaths, args: list[str]) -> int:
    if not args:
        d = get_default_slot(paths)
        print(f"기본 슬롯: {d}" if d else "기본 슬롯 미설정 (agy-gjc-mgr default <name>)")
        return 0
    target = args[0]
    if target in ("-", "clear", "none"):
        set_default_slot(paths, None)
        print("기본 슬롯 해제됨.")
        return 0
    if load_slot(paths, target) is None:
        _err(f"등록되지 않은 슬롯: {target}")
        return 1
    set_default_slot(paths, target)
    print(f"기본 슬롯 설정됨: {target}")
    return 0


def _cmd_gjc_models(paths: AppPaths, args: list[str]) -> int:
    as_json = False
    slot_name: str | None = None
    for a in args:
        if a == "--json":
            as_json = True
        elif not a.startswith("-") and slot_name is None:
            slot_name = a
    env = None
    if slot_name:
        slot = load_slot(paths, slot_name)
        if slot is None:
            _err(f"등록되지 않은 슬롯: {slot_name}")
            return 1
        try:
            env, _, _ = build_slot_env(paths, slot, for_gjc=True)
        except ValueError as exc:
            _err(str(exc))
            return 1
    ok, models, err = discover_gjc_agy_models(paths, env=env)
    if as_json:
        print(json.dumps({"ok": ok, "error": err, "models": [asdict(m) for m in models]}, indent=2, ensure_ascii=False))
        return 0 if ok else 1
    if not ok:
        _err(err)
        return 1
    if not models:
        print("(발견된 agy 모델 없음)")
        return 0
    print(f"{'MODEL':<34} {'CONTEXT':<8} {'MAX-OUT':<8} {'THINKING':<22} IMAGES")
    print(f"{'-----':<34} {'-------':<8} {'-------':<8} {'--------':<22} ------")
    for m in models:
        print(f"{m.selector:<34} {m.context:<8} {m.max_out:<8} {m.thinking:<22} {m.images}")
    return 0


def _cmd_gjc_profile(paths: AppPaths, args: list[str]) -> int:
    sub = args[0] if args else "show"
    rest = args[1:]

    if sub == "show":
        cfg = inspect_gjc_config(paths)
        print(f"GJC config.yml: {'존재' if cfg['config_exists'] else '없음'} ({paths.gjc_config_file})")
        print(f"GJC models.yml: {'존재' if cfg['models_exists'] else '없음'} ({paths.gjc_models_file})")
        print(f"기본 프로필 (modelProfile.default): {cfg['default_profile'] or '미설정'}")
        if cfg["model_roles"]:
            print("활성 modelRoles:")
            for k, v in cfg["model_roles"].items():
                print(f"  {k}: {v}")
        if cfg["profiles"]:
            print("등록된 profiles:")
            for pname, pdata in cfg["profiles"].items():
                req = ", ".join(pdata.get("required_providers") or [])
                print(f"  - {pname} (required_providers: [{req}])")
                for rk, rv in (pdata.get("model_mapping") or {}).items():
                    print(f"      {rk}: {rv}")
        else:
            print("등록된 커스텀 profiles 없음 (agy-gjc-mgr gjc-profile presets 로 추천 프리셋 확인)")
        return 0

    if sub == "presets":
        print("사용 가능한 GJC agy 역할 프리셋:")
        for key, data in GJC_AGY_PRESETS.items():
            print(f"  - {key:<18} {data['description']}")
        return 0

    if sub == "preview":
        if not rest or rest[0] not in GJC_AGY_PRESETS:
            _err(f"사용법: agy-gjc-mgr gjc-profile preview <{'|'.join(GJC_AGY_PRESETS)}>")
            return 1
        key = rest[0]
        preset = GJC_AGY_PRESETS[key]
        print(f"# {preset['description']}")
        print(render_profile_yaml(key, preset))
        print("# GJC 대화형 세션 명령:")
        for cmd in render_interactive_model_cmds(preset):
            print(f"  {cmd}")
        print(f"\n# 활성화: gjc --mpreset {key}")
        return 0

    if sub == "apply":
        if not rest:
            _err(f"사용법: agy-gjc-mgr gjc-profile apply <{'|'.join(GJC_AGY_PRESETS)}> [--profile-name <name>] [--dry-run]")
            return 1
        preset_key = rest[0]
        profile_name: str | None = None
        dry_run = False
        i = 1
        while i < len(rest):
            if rest[i] == "--profile-name" and i + 1 < len(rest):
                profile_name = rest[i + 1]
                i += 2
            elif rest[i] == "--dry-run":
                dry_run = True
                i += 1
            else:
                _err(f"알 수 없는 옵션: {rest[i]}")
                return 1
        ok, msg = apply_gjc_profile(paths, preset_key, profile_name=profile_name, dry_run=dry_run)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    _err("사용법: agy-gjc-mgr gjc-profile [show | presets | preview <preset> | apply <preset> [--profile-name <n>] [--dry-run]]")
    return 1


def _cmd_skills(paths: AppPaths, args: list[str]) -> int:
    sub = args[0] if args else "status"
    rest = args[1:]

    if sub == "status":
        st = get_skills_status(paths)
        print("스킬 · 커스터마이징 공유 현황:")
        for d in st.agy_dirs:
            mark = "✓" if d.exists else "·"
            detail = f"스킬 {d.skill_count}개, Claude링크 {d.claude_links}개" if d.exists else "없음"
            print(f"  {mark} {str(d.path):<44} ({detail})")
        print(f"  {'✓' if st.gemini_md_exists else '·'} {str(paths.gemini_dir / 'GEMINI.md'):<44} ({'존재' if st.gemini_md_exists else '없음'})")
        print(f"  {'✓' if st.mcp_config_exists else '·'} {str(paths.gemini_dir / 'config' / 'mcp_config.json'):<44} ({'존재' if st.mcp_config_exists else '없음'})")
        print(
            f"  {'◈' if st.claude_dir_exists else '·'} {str(paths.claude_skills_dir):<44} "
            f"(직접 {st.claude_direct_count}개, synced {st.claude_synced_count}개)"
        )
        if st.gjc_dir is not None:
            g = st.gjc_dir
            mark = "✓" if g.exists else "·"
            detail = (
                f"스킬 {g.skill_count}개, agents링크 {g.agents_links}개, Claude링크 {g.claude_links}개"
                if g.exists
                else "없음"
            )
            print(f"  {mark} {str(g.path):<44} ({detail})")
        return 0

    if sub == "link-claude":
        include_synced = "--include-synced" in rest
        linked, skipped, msgs = link_claude_to_agents(paths, include_synced=include_synced)
        for m in msgs:
            print(m)
        print(f"Claude → Agents 스킬 연결 완료: 새로 연결 {linked}개, 건너뜀 {skipped}개")
        return 0

    if sub == "unlink-claude":
        removed, msgs = unlink_claude_from_agents(paths)
        for m in msgs:
            print(m)
        print(f"Claude 스킬 연결 해제 완료: {removed}개 제거")
        return 0

    if sub == "link-gjc":
        source = "agents"
        include_synced = False
        i = 0
        while i < len(rest):
            if rest[i] == "--from" and i + 1 < len(rest):
                source = rest[i + 1]
                i += 2
            elif rest[i] == "--include-synced":
                include_synced = True
                i += 1
            else:
                _err(f"알 수 없는 옵션: {rest[i]}")
                return 1
        linked, skipped, msgs = link_to_gjc(paths, source=source, include_synced=include_synced)
        for m in msgs:
            print(m)
        print(f"{source} → GJC 스킬 연결 완료: 새로 연결 {linked}개, 건너뜀 {skipped}개")
        return 0

    if sub == "unlink-gjc":
        removed, msgs = unlink_from_gjc(paths)
        for m in msgs:
            print(m)
        print(f"GJC 스킬 링크 해제 완료: {removed}개 제거 (네이티브 스킬 유지)")
        return 0

    _err("사용법: agy-gjc-mgr skills [status | link-claude [--include-synced] | unlink-claude | link-gjc [--from agents|claude] | unlink-gjc]")
    return 1


def _cmd_doctor(paths: AppPaths, args: list[str]) -> int:
    as_json = "--json" in args
    rep = run_doctor(paths)
    if as_json:
        payload = {
            "agy_version": rep.agy_version,
            "gjc_version": rep.gjc_version,
            "ok_count": rep.ok_count,
            "warn_count": rep.warn_count,
            "fail_count": rep.fail_count,
            "auth_probe": asdict(rep.auth_probe),
            "running_procs": rep.running_procs,
            "checks": [asdict(c) for c in rep.checks],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0 if rep.fail_count == 0 else 1

    print(f"=== agy-gjc-mgr v{__version__} 환경 · Anti-Ban 진단 ===")
    for c in rep.checks:
        tag = {"ok": "[OK]  ", "warn": "[WARN]", "fail": "[FAIL]"}.get(c.level, "[INFO]")
        print(f"  {tag} ({c.category}) {c.message}")
        if c.hint:
            print(f"         ↳ {c.hint}")
    print(f"\n요약: OK={rep.ok_count}, WARN={rep.warn_count}, FAIL={rep.fail_count}")
    return 0 if rep.fail_count == 0 else 1


def _cmd_prompt(paths: AppPaths) -> int:
    name = os.environ.get("AGY_ACCT_ACTIVE") or get_default_slot(paths)
    if not name:
        return 0
    slot = load_slot(paths, name)
    if slot is None:
        return 0
    print(f"[agy:{slot.name}:{slot.mode}] ", end="")
    return 0


def _cmd_which(paths: AppPaths) -> int:
    active_env = os.environ.get("AGY_ACCT_ACTIVE", "")
    active_mode = os.environ.get("AGY_ACCT_MODE", "")
    print(f"현재 셸 활성 슬롯: {active_env} ({active_mode})" if active_env else "현재 셸 활성 슬롯: 없음")
    print(f"기록된 활성 OAuth 슬롯: {get_active_oauth(paths) or '없음'}")
    print(f"기본 슬롯: {get_default_slot(paths) or '미설정'}")
    probe = probe_agy_auth(paths)
    print(f"공식 agy 로그인 상태: {probe.status}" + (f" ({probe.email})" if probe.email else ""))
    return 0


def _cmd_completion(args: list[str]) -> int:
    sh = args[0] if args else "bash"
    subs = "tui dashboard gjc agy gjc-models gjc-profile list ls status usage add login logout switch mark-oauth rm remove default skills doctor prompt which completion help"
    if sh == "bash":
        print(
            f"""# agy-gjc-mgr bash completion — eval "$(agy-gjc-mgr completion bash)"
_agy_gjc_mgr() {{
  local cur prev subs base accts=""
  cur="${{COMP_WORDS[COMP_CWORD]}}"; prev="${{COMP_WORDS[COMP_CWORD-1]}}"
  subs="{subs}"
  base="${{AGY_ACCOUNTS_DIR:-$HOME/.agy-accounts}}"
  [[ -d "$base" ]] && accts="$(cd "$base" && for d in */; do [[ -d "$d" ]] && printf '%s ' "${{d%/}}"; done)"
  if [[ $COMP_CWORD -eq 1 ]]; then
    COMPREPLY=( $(compgen -W "$subs $accts" -- "$cur") ); return
  fi
  case "$prev" in
    gjc|agy|gjc-models|rm|remove|default|login|switch|mark-oauth|usage) COMPREPLY=( $(compgen -W "$accts" -- "$cur") );;
    gjc-profile) COMPREPLY=( $(compgen -W "show presets preview apply" -- "$cur") );;
    skills) COMPREPLY=( $(compgen -W "status link-claude unlink-claude link-gjc unlink-gjc" -- "$cur") );;
    completion) COMPREPLY=( $(compgen -W "bash zsh powershell" -- "$cur") );;
    *) COMPREPLY=( $(compgen -W "$accts" -- "$cur") );;
  esac
}}
complete -F _agy_gjc_mgr agy-gjc-mgr agm"""
        )
        return 0
    if sh == "zsh":
        print(
            f"""# agy-gjc-mgr zsh completion — eval "$(agy-gjc-mgr completion zsh)"
_agy_gjc_mgr() {{
  local base="${{AGY_ACCOUNTS_DIR:-$HOME/.agy-accounts}}"
  local -a subs accts
  subs=({subs})
  [[ -d "$base" ]] && accts=(${{(f)"$(cd "$base" && for d in */; do [[ -d "$d" ]] && echo "${{d%/}}"; done)"}})
  if (( CURRENT == 2 )); then compadd -- $subs $accts; else compadd -- $accts; fi
}}
compdef _agy_gjc_mgr agy-gjc-mgr agm"""
        )
        return 0
    if sh == "powershell":
        print(
            """# agy-gjc-mgr PowerShell completion
Register-ArgumentCompleter -Native -CommandName @('agy-gjc-mgr','agm') -ScriptBlock {
  param($wordToComplete, $commandAst, $cursorPosition)
  $subs = @('tui','dashboard','gjc','agy','gjc-models','gjc-profile','list','ls','status','usage','add','login','logout','switch','mark-oauth','rm','remove','default','skills','doctor','prompt','which','completion','help')
  $subs | Where-Object { $_ -like "$wordToComplete*" } | ForEach-Object {
    [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_)
  }
}"""
        )
        return 0
    _err("지원 셸: bash | zsh | powershell")
    return 1


def _cmd_tui(paths: AppPaths, args: list[str]) -> int:
    snapshot = False
    tab = 0
    i = 0
    while i < len(args):
        if args[i] == "--snapshot":
            snapshot = True
            i += 1
        elif args[i] == "--tab" and i + 1 < len(args):
            tab = {"slots": 0, "gjc": 1, "doctor": 2, "health": 2}.get(args[i + 1].lower(), 0)
            i += 2
        else:
            _err(f"알 수 없는 옵션: {args[i]}")
            return 1

    if snapshot:
        state = load_dashboard_state(paths, initial_tab=tab)
        print(render_snapshot(state))
        return 0

    req: LaunchRequest | None = run_tui(paths, initial_tab=tab)
    if req is None:
        return 0
    if req.target == "gjc":
        launch_args: list[str] = []
        if req.slot_name:
            launch_args.append(req.slot_name)
        launch_args.extend(["--agy-mode", req.agy_mode, "--permission-mode", req.permission_mode])
        return _cmd_launch_gjc(paths, launch_args)
    return _cmd_launch_agy(paths, req.slot_name, [])


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    paths = AppPaths.from_env()

    if not args:
        return _cmd_tui(paths, [] if (sys.stdin.isatty() and sys.stdout.isatty()) else ["--snapshot"])

    cmd = args[0]
    rest = args[1:]

    if cmd in ("-h", "--help", "help"):
        _print_help()
        return 0
    if cmd in ("-V", "--version"):
        print(f"agy-gjc-mgr {__version__}")
        return 0
    if cmd in ("tui", "dashboard"):
        return _cmd_tui(paths, rest)
    if cmd == "gjc":
        return _cmd_launch_gjc(paths, rest)
    if cmd == "agy":
        slot_arg = rest[0] if (rest and not rest[0].startswith("-") and load_slot(paths, rest[0]) is not None) else None
        pass_args = rest[1:] if slot_arg is not None else rest
        return _cmd_launch_agy(paths, slot_arg, pass_args)
    if cmd in ("list", "ls"):
        return _cmd_list_or_status(paths, rest, detailed=False)
    if cmd == "status":
        return _cmd_list_or_status(paths, rest, detailed=True)
    if cmd == "usage":
        return _cmd_usage(paths, rest)
    if cmd == "add":
        return _cmd_add(paths, rest)
    if cmd == "login":
        return _cmd_login(paths, rest)
    if cmd == "logout":
        return _cmd_logout(paths, rest)
    if cmd == "switch":
        return _cmd_switch(paths, rest)
    if cmd == "mark-oauth":
        return _cmd_mark_oauth(paths, rest)
    if cmd in ("rm", "remove"):
        return _cmd_rm(paths, rest)
    if cmd == "default":
        return _cmd_default(paths, rest)
    if cmd == "gjc-models":
        return _cmd_gjc_models(paths, rest)
    if cmd == "gjc-profile":
        return _cmd_gjc_profile(paths, rest)
    if cmd == "skills":
        return _cmd_skills(paths, rest)
    if cmd == "doctor":
        return _cmd_doctor(paths, rest)
    if cmd == "prompt":
        return _cmd_prompt(paths)
    if cmd == "which":
        return _cmd_which(paths)
    if cmd == "completion":
        return _cmd_completion(rest)

    # Shorthand compatible with agy-acct: `agy-gjc-mgr <slot> [agy-args...]`
    if load_slot(paths, cmd) is not None:
        return _cmd_launch_agy(paths, cmd, rest)

    _err(f"알 수 없는 명령 또는 등록되지 않은 슬롯: '{cmd}'")
    _err("도움말: agy-gjc-mgr --help")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
