"""Cross-platform Anti-Ban guard engine for agy & gjc OAuth slots.

Strictly adheres to Anti-Ban principles:
- Never reads, copies, exports, or swaps OS Keyring secrets.
- Uses official `agy login --status` (with Windows `cmdkey.exe /list` boolean fallback).
- Blocks OAuth switches while agy / agy acp / antigravity processes are running.
- Blocks OAuth switches when an existing OAuth session is still logged in.
- Enforces cooldown between OAuth switches.
- Verifies signed-in email alignment against optional slot ACCOUNT_EMAIL metadata.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import (
    AppPaths,
    Slot,
    get_active_oauth,
    get_last_oauth_switch,
    is_windows,
    set_active_oauth,
    set_last_oauth_switch,
)

SIGNED_IN_RE = re.compile(
    r"Signed\s+in\s+as\s+([^\s()]+)(?:\s*\(([^)]+)\))?",
    re.IGNORECASE,
)

CLEAN_AUTH_UNSET_KEYS = (
    "GEMINI_API_KEY",
    "GOOGLE_GEMINI_BASE_URL",
    "AGY_ADC_AUTH",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_QUOTA_PROJECT",
    "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_CLOUD_LOCATION",
    "CLOUDSDK_CONFIG",
)

SELF_COMMAND_EXCLUDES = ("agy-gjc-mgr", "agy-acct", "agy_gjc_mgr", "agm", "aga")


@dataclass(frozen=True)
class AuthProbeResult:
    status: str  # "present" | "absent" | "unknown"
    email: str | None = None
    provider: str | None = None
    source: str = "unknown"  # "agy-login-status" | "cmdkey" | "unknown"
    raw_output: str = ""


@dataclass
class SwitchResult:
    ok: bool
    messages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blocked_reason: str = ""


def _clean_oauth_probe_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in CLEAN_AUTH_UNSET_KEYS:
        env.pop(key, None)
    return env


def _probe_windows_cmdkey() -> AuthProbeResult:
    if not is_windows() or not shutil.which("cmdkey.exe"):
        return AuthProbeResult(status="unknown", source="unknown")
    try:
        proc = subprocess.run(
            ["cmdkey.exe", "/list"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return AuthProbeResult(status="unknown", source="unknown")
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        return AuthProbeResult(status="unknown", source="unknown", raw_output=out.strip())
    if "gemini:antigravity" in out.lower():
        return AuthProbeResult(status="present", source="cmdkey", raw_output="gemini:antigravity present")
    return AuthProbeResult(status="absent", source="cmdkey", raw_output="gemini:antigravity absent")


def probe_agy_auth(paths: AppPaths, timeout: float = 5.0) -> AuthProbeResult:
    """Probe current OAuth auth state using official `agy login --status`."""
    try:
        proc = subprocess.run(
            [paths.agy_bin, "login", "--status"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_clean_oauth_probe_env(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return _probe_windows_cmdkey() if is_windows() else AuthProbeResult(status="unknown", source="unknown")

    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    low = combined.lower()

    if proc.returncode == 0:
        m = SIGNED_IN_RE.search(combined)
        email = m.group(1).strip() if m else None
        provider = m.group(2).strip() if (m and m.group(2)) else None
        return AuthProbeResult(
            status="present",
            email=email,
            provider=provider,
            source="agy-login-status",
            raw_output=combined,
        )

    # Older agy CLI might not recognize --status flag.
    if any(
        tok in low
        for tok in (
            "flag provided but not defined",
            "unknown flag",
            "unrecognized option",
            "usage of agy",
        )
    ):
        return _probe_windows_cmdkey() if is_windows() else AuthProbeResult(
            status="unknown", source="unknown", raw_output=combined
        )

    if proc.returncode == 1:
        return AuthProbeResult(
            status="absent",
            source="agy-login-status",
            raw_output=combined,
        )

    return _probe_windows_cmdkey() if is_windows() else AuthProbeResult(
        status="unknown", source="unknown", raw_output=combined
    )


def _ancestor_pids(pid_map: dict[int, int], start_pid: int) -> set[int]:
    seen: set[int] = set()
    cur = start_pid
    while cur > 1 and cur not in seen:
        seen.add(cur)
        parent = pid_map.get(cur, 0)
        if parent <= 0 or parent == cur:
            break
        cur = parent
    return seen


def _is_agy_command_line(args_str: str) -> bool:
    low = args_str.lower()
    if any(excl in low for excl in SELF_COMMAND_EXCLUDES):
        return False
    try:
        tokens = shlex.split(args_str)
    except ValueError:
        tokens = args_str.split()
    if not tokens:
        return False
    first = Path(tokens[0]).name.lower()
    if first in ("agy", "agy.exe", "antigravity", "antigravity.exe"):
        return True
    return False


def list_running_agy_procs(paths: AppPaths) -> list[str]:
    """Return human-readable list of running agy / agy acp / antigravity processes."""
    if is_windows():
        if not shutil.which("tasklist.exe"):
            return []
        try:
            proc = subprocess.run(
                ["tasklist.exe", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        found: list[str] = []
        for line in (proc.stdout or "").splitlines():
            parts = [p.strip().strip('"') for p in line.split(",")]
            if len(parts) < 2:
                continue
            name, pid = parts[0], parts[1]
            if name.lower() in ("agy.exe", "antigravity.exe"):
                found.append(f"{name} (PID {pid})")
        return found

    try:
        proc = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,args="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []

    rows: list[tuple[int, int, str]] = []
    pid_map: dict[int, int] = {}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        cmd = parts[2]
        rows.append((pid, ppid, cmd))
        pid_map[pid] = ppid

    excluded = _ancestor_pids(pid_map, os.getpid())
    found: list[str] = []
    for pid, _ppid, cmd in rows:
        if pid in excluded:
            continue
        if _is_agy_command_line(cmd):
            found.append(f"PID {pid}: {cmd}")
    return found


def check_oauth_launch_guard(
    paths: AppPaths,
    slot: Slot,
    auth_probe: AuthProbeResult | None = None,
) -> list[str]:
    """Return blocking error messages if launching an oauth slot violates Anti-Ban guards."""
    if slot.mode != "oauth":
        return []
    errors: list[str] = []
    active = get_active_oauth(paths)
    if active and active != slot.name:
        errors.append(
            f"안전 차단: 현재 활성 OAuth 슬롯은 '{active}' 입니다 ('{slot.name}' 이 아님). "
            f"먼저 'agy-gjc-mgr switch {slot.name}' 로 안전 전환 가드를 통과하세요."
        )
    probe = auth_probe if auth_probe is not None else probe_agy_auth(paths)
    if (
        slot.account_email
        and probe.status == "present"
        and probe.email
        and probe.email.lower() != slot.account_email.lower()
    ):
        errors.append(
            f"계정 불일치 차단: 슬롯 '{slot.name}' 기대 계정({slot.account_email})과 "
            f"현재 agy 로그인 계정({probe.email})이 다릅니다. "
            f"'agy-gjc-mgr switch {slot.name}' 또는 'agy-gjc-mgr mark-oauth {slot.name}' 로 정렬하세요."
        )
    return errors


def run_official_logout(paths: AppPaths, force: bool = False) -> tuple[bool, list[str]]:
    """Run official `agy logout` after checking running agy processes."""
    msgs: list[str] = []
    procs = list_running_agy_procs(paths)
    if procs and not force:
        msgs.append("안전 차단: 실행 중인 agy / Antigravity 프로세스가 있어 로그아웃할 수 없습니다:")
        msgs.extend(f"  - {p}" for p in procs)
        msgs.append("모든 agy/Antigravity/gjc(agy 세션)를 종료하거나 '--force' 를 사용하세요.")
        return False, msgs
    if procs and force:
        msgs.append("⚠ --force 로 실행 중 프로세스 경고를 건너뛰고 공식 agy logout 을 실행합니다.")
    try:
        proc = subprocess.run(
            [paths.agy_bin, "logout"],
            capture_output=True,
            text=True,
            timeout=15,
            env=_clean_oauth_probe_env(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        msgs.append(f"agy logout 실행 실패: {exc}")
        return False, msgs
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        msgs.append(f"agy logout 실패 (exit {proc.returncode}): {out}")
        return False, msgs
    if out:
        msgs.append(out)
    msgs.append("공식 agy logout 완료.")
    return True, msgs


def run_oauth_switch(
    paths: AppPaths,
    target_slot: Slot,
    *,
    force: bool = False,
    interactive: bool = False,
    confirm_fn: Callable[[str], bool] | None = None,
    logout_confirm_fn: Callable[[str], bool] | None = None,
    now_ts: int | None = None,
) -> SwitchResult:
    """Execute 3-layer Anti-Ban OAuth switch guard and update active OAuth metadata."""
    res = SwitchResult(ok=False)
    if target_slot.mode != "oauth":
        res.ok = True
        res.messages.append(
            f"'{target_slot.name}' 은 '{target_slot.mode}' 모드입니다 — "
            f"OS Keyring을 공유하지 않으므로 switch 없이 바로 실행 가능합니다."
        )
        return res

    active = get_active_oauth(paths)
    if active == target_slot.name:
        res.ok = True
        res.messages.append(f"이미 활성 OAuth 슬롯이 '{target_slot.name}' 입니다.")
        return res

    # Guard 1: Running agy / agy acp / antigravity processes
    procs = list_running_agy_procs(paths)
    if procs:
        if force:
            res.warnings.append("⚠ --force 로 실행 중 프로세스 차단을 우회합니다 (리프레시 토큰 경합 위험):")
            res.warnings.extend(f"  - {p}" for p in procs)
        else:
            res.blocked_reason = "running_processes"
            res.messages.append("안전 차단: 실행 중인 agy / agy acp / Antigravity 프로세스가 있습니다.")
            res.messages.extend(f"  - {p}" for p in procs)
            res.messages.append(
                "모든 agy CLI, Antigravity App/IDE, gjc(agy 세션)를 종료한 뒤 다시 시도하세요. "
                f"(강제 진행: agy-gjc-mgr switch {target_slot.name} --force)"
            )
            return res

    # Guard 2: Official auth session must be logged out before switching
    probe = probe_agy_auth(paths)
    need_logout = probe.status == "present" and (
        bool(active)
        or (
            bool(target_slot.account_email)
            and bool(probe.email)
            and probe.email.lower() != target_slot.account_email.lower()
        )
    )
    if need_logout:
        if force:
            res.warnings.append(
                "⚠ --force 로 기존 로그인 세션 확인을 우회합니다 "
                f"(현재 상태: {probe.email or probe.source})."
            )
        elif interactive and not procs and logout_confirm_fn is not None:
            who = f" ({probe.email})" if probe.email else ""
            if logout_confirm_fn(f"기존 OAuth 세션{who}이 로그인되어 있습니다. 지금 공식 'agy logout'을 실행할까요? [y/N] "):
                ok_out, out_msgs = run_official_logout(paths, force=False)
                res.messages.extend(out_msgs)
                if not ok_out:
                    res.blocked_reason = "logout_failed"
                    return res
                probe = probe_agy_auth(paths)
                if probe.status == "present":
                    res.blocked_reason = "still_logged_in"
                    res.messages.append("안전 차단: agy logout 이후에도 로그인 세션이 남아 있습니다.")
                    return res
            else:
                res.blocked_reason = "logged_in"
                res.messages.append("전환 취소됨. 먼저 'agy logout' 실행 후 다시 시도하세요.")
                return res
        else:
            res.blocked_reason = "logged_in"
            who = f" ({probe.email})" if probe.email else ""
            res.messages.append(
                f"안전 차단: 현재 OAuth 세션{who}이 아직 로그인되어 있습니다 (source={probe.source})."
            )
            res.messages.append("공식 순서를 먼저 완료하세요:")
            res.messages.append("  1) 'agy logout' (또는 'agy-gjc-mgr logout') 실행")
            res.messages.append(f"  2) 다시 'agy-gjc-mgr switch {target_slot.name}' 실행")
            res.messages.append(
                f"  ※ 이미 '{target_slot.name}' 계정으로 로그인된 상태라면: "
                f"agy-gjc-mgr mark-oauth {target_slot.name}"
            )
            return res

    # Guard 3: Rapid switch cooldown
    now = int(now_ts if now_ts is not None else time.time())
    last_ts = get_last_oauth_switch(paths)
    cooldown = paths.oauth_cooldown_sec
    if last_ts is not None and cooldown > 0:
        elapsed = now - last_ts
        if elapsed < cooldown:
            remain = cooldown - elapsed
            res.warnings.append(
                f"⚠ 정지 예방 경고: 마지막 OAuth 전환 후 {max(0, elapsed // 60)}분 지났습니다 "
                f"(권장 쿨다운 {cooldown // 60}분, 남은 시간 {(remain + 59) // 60}분)."
            )
            if force:
                res.warnings.append("⚠ --force 로 쿨다운 확인을 건너뜁니다.")
            elif interactive and confirm_fn is not None:
                if not confirm_fn("정말 지금 OAuth 계정을 전환할까요? [y/N] "):
                    res.blocked_reason = "cooldown_cancelled"
                    res.messages.append("전환 취소됨.")
                    return res
            else:
                res.blocked_reason = "cooldown"
                res.messages.append(
                    "안전 차단: 비대화형 환경에서는 쿨다운 중 OAuth 전환을 차단합니다 (--force 로만 우회 가능)."
                )
                return res

    set_active_oauth(paths, target_slot.name)
    set_last_oauth_switch(paths, now)
    res.ok = True
    res.messages.append(f"활성 OAuth 슬롯 전환됨: {active or '없음'} → {target_slot.name}")
    res.messages.append(
        f"이제 'agy-gjc-mgr login {target_slot.name}' 또는 'agy-gjc-mgr gjc {target_slot.name}' 를 실행하세요."
    )
    return res
