"""Comprehensive environment, GJC harness, and Anti-Ban hygiene diagnostics."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field

from .config import (
    AppPaths,
    check_key_file_permissions,
    get_active_oauth,
    global_settings_has_gemini_provider,
    has_leaked_api_key,
    list_slots,
    load_slot,
)
from .guard import AuthProbeResult, list_running_agy_procs, probe_agy_auth
from .skills import SkillsStatus, get_skills_status


@dataclass(frozen=True)
class CheckItem:
    level: str  # "ok" | "warn" | "fail"
    category: str
    message: str
    hint: str = ""


@dataclass
class DoctorReport:
    checks: list[CheckItem] = field(default_factory=list)
    agy_version: str = ""
    gjc_version: str = ""
    auth_probe: AuthProbeResult = field(default_factory=lambda: AuthProbeResult(status="unknown"))
    running_procs: list[str] = field(default_factory=list)
    skills_status: SkillsStatus = field(default_factory=SkillsStatus)

    @property
    def ok_count(self) -> int:
        return sum(1 for c in self.checks if c.level == "ok")

    @property
    def warn_count(self) -> int:
        return sum(1 for c in self.checks if c.level == "warn")

    @property
    def fail_count(self) -> int:
        return sum(1 for c in self.checks if c.level == "fail")


def _get_cmd_version(binary: str, args: list[str]) -> tuple[bool, str, str]:
    resolved = shutil.which(binary)
    if not resolved:
        return False, "", ""
    try:
        proc = subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True, resolved, "unknown"
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    first_line = out.splitlines()[0].strip() if out else "unknown"
    return True, resolved, first_line


def _check_acp_ready(agy_bin: str) -> bool:
    try:
        proc = subprocess.run(
            [agy_bin, "acp", "--help"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def run_doctor(paths: AppPaths) -> DoctorReport:
    report = DoctorReport()

    # 1. agy binary & ACP readiness
    agy_found, agy_resolved, agy_ver = _get_cmd_version(paths.agy_bin, ["--version"])
    if agy_found:
        report.agy_version = agy_ver
        report.checks.append(CheckItem("ok", "binary", f"agy 바이너리: {agy_resolved} ({agy_ver})"))
        if _check_acp_ready(paths.agy_bin):
            report.checks.append(CheckItem("ok", "acp", "agy acp stdio 서버 지원 확인됨"))
        else:
            report.checks.append(
                CheckItem(
                    "warn",
                    "acp",
                    "agy acp --help 확인 실패",
                    "GJC 브리지 모드를 쓰려면 최신 Google Antigravity CLI가 필요합니다.",
                )
            )
    else:
        report.checks.append(
            CheckItem(
                "fail",
                "binary",
                f"agy 바이너리를 찾을 수 없습니다: {paths.agy_bin}",
                "Google Antigravity CLI를 설치하거나 AGY_ACCT_BIN 을 설정하세요.",
            )
        )

    # 2. gjc binary
    gjc_found, gjc_resolved, gjc_ver = _get_cmd_version(paths.gjc_bin, ["--version"])
    if gjc_found:
        report.gjc_version = gjc_ver
        report.checks.append(CheckItem("ok", "binary", f"gjc 바이너리: {gjc_resolved} ({gjc_ver})"))
    else:
        report.checks.append(
            CheckItem(
                "warn",
                "binary",
                f"gjc 바이너리를 찾을 수 없습니다: {paths.gjc_bin}",
                "GJC 하네스 통합을 쓰려면 gajae-code(gjc)를 설치하거나 GJC_BIN 을 설정하세요.",
            )
        )

    # 3. Auth probe & active OAuth email alignment
    probe = probe_agy_auth(paths)
    report.auth_probe = probe
    active = get_active_oauth(paths)
    if probe.status == "present":
        who = f"{probe.email} ({probe.provider or 'OAuth'})" if probe.email else f"로그인됨 ({probe.source})"
        report.checks.append(CheckItem("ok", "auth", f"agy OAuth 상태: {who} [활성 슬롯: {active or '미기록'}]"))
    elif probe.status == "absent":
        report.checks.append(
            CheckItem("ok", "auth", f"agy OAuth 상태: 로그아웃됨 [활성 슬롯: {active or '없음'}]")
        )
    else:
        report.checks.append(
            CheckItem(
                "warn",
                "auth",
                f"agy OAuth 상태 확인 불가 (source={probe.source})",
                "agy 1.5.30+ 로 업데이트하면 전 플랫폼에서 공식 'agy login --status' 를 지원합니다.",
            )
        )

    if active:
        active_slot = load_slot(paths, active)
        if active_slot is None:
            report.checks.append(
                CheckItem(
                    "warn",
                    "auth",
                    f"기록된 활성 OAuth 슬롯 '{active}' 디렉터리가 존재하지 않습니다.",
                    "agy-gjc-mgr mark-oauth <slot> 으로 정리하세요.",
                )
            )
        elif (
            active_slot.account_email
            and probe.status == "present"
            and probe.email
            and probe.email.lower() != active_slot.account_email.lower()
        ):
            report.checks.append(
                CheckItem(
                    "fail",
                    "anti-ban",
                    f"OAuth 계정 불일치: 활성 슬롯 '{active}'({active_slot.account_email}) != 현재 agy 로그인({probe.email})",
                    f"'agy-gjc-mgr switch <target>' 또는 'agy-gjc-mgr mark-oauth <slot>' 로 정렬하세요.",
                )
            )
        elif active_slot.account_email and probe.status == "present" and probe.email:
            report.checks.append(
                CheckItem("ok", "anti-ban", f"OAuth 이메일 정합성 일치: {active} ↔ {probe.email}")
            )

    # 4. Running processes
    procs = list_running_agy_procs(paths)
    report.running_procs = procs
    if procs:
        report.checks.append(
            CheckItem(
                "warn",
                "anti-ban",
                f"실행 중인 agy/Antigravity 프로세스 {len(procs)}개 감지 (OAuth 전환 전 종료 필요)",
            )
        )
    else:
        report.checks.append(CheckItem("ok", "anti-ban", "실행 중인 agy/Antigravity 프로세스 없음"))

    # 5. Shared data directories
    if paths.agy_data_dir.is_dir():
        parts = [
            name
            for name in ("conversations", "brain", "conversation_summaries.db")
            if (paths.agy_data_dir / name).exists()
        ]
        report.checks.append(
            CheckItem("ok", "storage", f"Antigravity 공유 경로: {paths.agy_data_dir} ({', '.join(parts) or '초기'})")
        )
    else:
        report.checks.append(
            CheckItem("warn", "storage", f"Antigravity 공유 경로가 아직 없습니다: {paths.agy_data_dir}")
        )

    if paths.gjc_dir.is_dir():
        report.checks.append(CheckItem("ok", "storage", f"GJC 에이전트 경로: {paths.gjc_dir}"))
    else:
        report.checks.append(CheckItem("warn", "storage", f"GJC 에이전트 경로가 아직 없습니다: {paths.gjc_dir}"))

    # 6. Global settings.json conflict
    if global_settings_has_gemini_provider(paths):
        report.checks.append(
            CheckItem(
                "warn",
                "config",
                "전역 settings.json 에 '\"modelProvider\": \"gemini\"' 가 고정되어 있습니다.",
                "oauth/adc 슬롯 실행 시 GEMINI_API_KEY 를 요구하며 충돌할 수 있습니다.",
            )
        )
    else:
        report.checks.append(CheckItem("ok", "config", "전역 settings.json 정상 (modelProvider 미고정)"))

    # 7. Slot secret hygiene & gcloud check
    slots = list_slots(paths)
    has_adc = any(s.mode == "adc" for s in slots)
    hygiene_issues = 0
    for s in slots:
        if has_leaked_api_key(s.conf_path):
            hygiene_issues += 1
            report.checks.append(
                CheckItem(
                    "warn",
                    "hygiene",
                    f"시크릿 위생 경고: {s.conf_path} 안에 API 키 패턴이 감지되었습니다.",
                    "slot.conf 에서 키를 제거하고 api.key (chmod 600) 로 분리하세요.",
                )
            )
        secure, oct_mode = check_key_file_permissions(s.api_key_path)
        if not secure:
            hygiene_issues += 1
            report.checks.append(
                CheckItem(
                    "warn",
                    "hygiene",
                    f"권한 경고: {s.api_key_path} 권한이 {oct_mode} 입니다 (chmod 600 권장).",
                )
            )
    if slots and hygiene_issues == 0:
        report.checks.append(CheckItem("ok", "hygiene", f"등록된 슬롯 {len(slots)}개 시크릿/권한 위생 정상"))

    if has_adc:
        gcloud = shutil.which("gcloud")
        if gcloud:
            report.checks.append(CheckItem("ok", "binary", f"gcloud CLI: {gcloud}"))
        else:
            report.checks.append(
                CheckItem("warn", "binary", "adc 슬롯이 등록되어 있으나 gcloud CLI 가 PATH 에 없습니다.")
            )

    # 8. Skills status
    report.skills_status = get_skills_status(paths)
    return report
