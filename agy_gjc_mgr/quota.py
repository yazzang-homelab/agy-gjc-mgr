"""Live quota retrieval and formatting via official `agy usage --json`."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .config import AppPaths, get_active_oauth, load_slot
from .guard import CLEAN_AUTH_UNSET_KEYS


@dataclass(frozen=True)
class QuotaBucket:
    id: str
    name: str
    window: str
    remaining_fraction: float
    reset_time: str = ""
    disabled: bool = False
    description: str = ""

    @property
    def percent(self) -> int:
        val = max(0.0, min(1.0, self.remaining_fraction))
        return int(round(val * 100))


@dataclass(frozen=True)
class QuotaGroup:
    name: str
    description: str = ""
    buckets: list[QuotaBucket] = field(default_factory=list)


@dataclass
class QuotaReport:
    ok: bool
    mode: str = "oauth"
    slot_name: str = ""
    groups: list[QuotaGroup] = field(default_factory=list)
    note: str = ""
    error: str = ""
    raw_response: str = ""


def parse_usage_json(raw_json_str: str, slot_name: str = "", mode: str = "oauth") -> QuotaReport:
    """Parse output of `agy usage --json`."""
    raw = raw_json_str.strip()
    if not raw:
        return QuotaReport(ok=False, mode=mode, slot_name=slot_name, error="빈 usage 응답입니다.")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return QuotaReport(
            ok=False,
            mode=mode,
            slot_name=slot_name,
            error=f"usage JSON 파싱 실패: {exc}",
            raw_response=raw,
        )

    if not isinstance(payload, dict):
        return QuotaReport(
            ok=False,
            mode=mode,
            slot_name=slot_name,
            error="예상치 못한 usage JSON 형식입니다.",
            raw_response=raw,
        )

    cmd_data = ((payload.get("command") or {}).get("data") or {})
    raw_groups = cmd_data.get("groups")
    if not isinstance(raw_groups, list):
        status = payload.get("status", "")
        resp = payload.get("response", "")
        return QuotaReport(
            ok=False,
            mode=mode,
            slot_name=slot_name,
            error=f"usage 그룹 데이터가 없습니다 (status={status}).",
            raw_response=str(resp or raw),
        )

    groups: list[QuotaGroup] = []
    for g in raw_groups:
        if not isinstance(g, dict):
            continue
        buckets: list[QuotaBucket] = []
        for b in g.get("buckets") or []:
            if not isinstance(b, dict):
                continue
            try:
                frac = float(b.get("remaining_fraction", 0.0))
            except (TypeError, ValueError):
                frac = 0.0
            buckets.append(
                QuotaBucket(
                    id=str(b.get("id", "")),
                    name=str(b.get("name", "")),
                    window=str(b.get("window", "")),
                    remaining_fraction=frac,
                    reset_time=str(b.get("reset_time", "") or ""),
                    disabled=bool(b.get("disabled", False)),
                    description=str(b.get("description", "") or ""),
                )
            )
        groups.append(
            QuotaGroup(
                name=str(g.get("name", "Unknown")),
                description=str(g.get("description", "") or ""),
                buckets=buckets,
            )
        )

    return QuotaReport(
        ok=True,
        mode=mode,
        slot_name=slot_name,
        groups=groups,
        note=str(cmd_data.get("description", "") or ""),
        raw_response=str(payload.get("response", "") or ""),
    )


def format_countdown(iso_reset_time: str, now: datetime | None = None) -> str:
    """Convert UTC ISO timestamp to compact countdown string (e.g. '6d 8h', '4h 51m')."""
    if not iso_reset_time:
        return "-"
    try:
        ts = iso_reset_time.strip()
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        target = datetime.fromisoformat(ts)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
    except ValueError:
        return iso_reset_time

    ref = now if now is not None else datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    delta_sec = int((target - ref).total_seconds())
    if delta_sec <= 0:
        return "now"
    days, rem = divmod(delta_sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{max(1, mins)}m"


def render_progress_bar(fraction: float, width: int = 16, disabled: bool = False) -> str:
    if disabled:
        inner = "disabled".center(width)
        return f"[{inner}]  -- "
    clamped = max(0.0, min(1.0, fraction))
    filled = int(round(clamped * width))
    bar = "█" * filled + "░" * (width - filled)
    pct = int(round(clamped * 100))
    return f"[{bar}] {pct:3d}%"


def fetch_quota(paths: AppPaths, slot_name: str | None = None, timeout: float = 15.0) -> QuotaReport:
    """Fetch live quota via official `agy usage --json` without violating Anti-Ban rules."""
    env = dict(os.environ)
    mode = "oauth"
    resolved_name = slot_name or ""

    if slot_name:
        slot = load_slot(paths, slot_name)
        if slot is None:
            return QuotaReport(ok=False, slot_name=slot_name, error=f"등록되지 않은 계정 슬롯: {slot_name}")
        mode = slot.mode
        if mode == "api":
            return QuotaReport(
                ok=True,
                mode="api",
                slot_name=slot.name,
                note=(
                    f"'{slot.name}' 은 Gemini API Key(api) 모드입니다. "
                    "Antigravity 구독 쿼터 대신 Google AI Studio / GCP 종량제 과금이 적용됩니다."
                ),
            )
        if mode == "adc":
            adc_file = slot.resolved_adc_file
            if not adc_file.is_file() or adc_file.stat().st_size == 0:
                return QuotaReport(
                    ok=False,
                    mode="adc",
                    slot_name=slot.name,
                    error=f"'{slot.name}' 의 ADC 자격증명이 없습니다: {adc_file}",
                )
            env.pop("GEMINI_API_KEY", None)
            env.pop("GOOGLE_GEMINI_BASE_URL", None)
            env["AGY_ADC_AUTH"] = "true"
            env["GOOGLE_APPLICATION_CREDENTIALS"] = str(adc_file)
            env["CLOUDSDK_CONFIG"] = str(slot.gcloud_dir)
            if slot.gcp_project:
                env["GOOGLE_CLOUD_QUOTA_PROJECT"] = slot.gcp_project
                env["GOOGLE_CLOUD_PROJECT"] = slot.gcp_project
            if slot.gcp_location:
                env["GOOGLE_CLOUD_LOCATION"] = slot.gcp_location
        else:
            active = get_active_oauth(paths)
            if active and active != slot.name:
                return QuotaReport(
                    ok=False,
                    mode="oauth",
                    slot_name=slot.name,
                    error=(
                        f"현재 활성 OAuth 슬롯은 '{active}' 입니다 ('{slot.name}' 아님). "
                        "오프라인 OAuth 쿼터 프로빙은 Anti-Ban 정책상 지원하지 않습니다."
                    ),
                )
            for key in CLEAN_AUTH_UNSET_KEYS:
                env.pop(key, None)
    else:
        for key in CLEAN_AUTH_UNSET_KEYS:
            env.pop(key, None)

    try:
        proc = subprocess.run(
            [paths.agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return QuotaReport(
            ok=False,
            mode=mode,
            slot_name=resolved_name,
            error=f"agy usage 실행 실패: {exc}",
        )

    if proc.returncode != 0:
        err_txt = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        return QuotaReport(
            ok=False,
            mode=mode,
            slot_name=resolved_name,
            error=f"agy usage 오류 (exit {proc.returncode}): {err_txt}",
        )

    return parse_usage_json(proc.stdout or "", slot_name=resolved_name, mode=mode)
