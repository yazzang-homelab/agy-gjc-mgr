"""First-class GJC (gajae-code) harness integration, ACP bridge launch, and role profiles."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .config import (
    AppPaths,
    Slot,
    atomic_write_text,
    ensure_api_settings_provider,
    ensure_dir,
    global_settings_has_gemini_provider,
    is_windows,
    slot_api_key_value,
)
from .guard import CLEAN_AUTH_UNSET_KEYS

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - stdlib fallback when PyYAML absent
    yaml = None

VALID_GJC_AGY_MODES = frozenset({"bridge", "agent"})
VALID_GJC_PERM_MODES = frozenset({"allow", "deny"})


@dataclass(frozen=True)
class GjcModel:
    provider: str
    model: str
    context: str
    max_out: str
    thinking: str
    images: str

    @property
    def selector(self) -> str:
        return f"{self.provider}/{self.model}"


GJC_AGY_PRESETS: dict[str, dict[str, Any]] = {
    "agy-balanced": {
        "description": "Neon 메인 라우터 + Carbon 실행 + Opus 5.5 크리틱 (권장 기본)",
        "required_providers": ["agy"],
        "model_mapping": {
            "default": "agy/gemini-4-neon:high",
            "executor": "agy/gemini-4-carbon:medium",
            "architect": "agy/gemini-4-neon:xhigh",
            "planner": "agy/gemini-pro-orchestrator-neon",
            "critic": "agy/claude-opus-5-5:high",
        },
    },
    "agy-gemini-only": {
        "description": "Gemini 버킷 전용 (Claude/GPT 주간 한도 소진 시 안정 운영)",
        "required_providers": ["agy"],
        "model_mapping": {
            "default": "agy/gemini-4-neon:high",
            "executor": "agy/gemini-4-carbon:high",
            "architect": "agy/gemini-4-neon:xhigh",
            "planner": "agy/gemini-pro-orchestrator-neon",
            "critic": "agy/gemini-4-hydrogen:high",
        },
    },
    "agy-neon-max": {
        "description": "고난도 설계·추론 집중 (Neon xhigh 중심 + Opus 5.5 크리틱)",
        "required_providers": ["agy"],
        "model_mapping": {
            "default": "agy/gemini-4-neon:xhigh",
            "executor": "agy/gemini-4-neon:high",
            "architect": "agy/gemini-4-neon:xhigh",
            "planner": "agy/gemini-pro-orchestrator-neon",
            "critic": "agy/claude-opus-5-5:high",
        },
    },
    "agy-economy": {
        "description": "긴 세션·쿼터 절약형 (Carbon + Hydrogen + Argon 오케스트레이터)",
        "required_providers": ["agy"],
        "model_mapping": {
            "default": "agy/gemini-4-carbon:medium",
            "executor": "agy/gemini-4-hydrogen:medium",
            "architect": "agy/gemini-4-carbon:high",
            "planner": "agy/gemini-pro-orchestrator-argon",
            "critic": "agy/gemini-4-hydrogen:low",
        },
    },
}


def parse_gjc_models_output(text: str) -> list[GjcModel]:
    """Parse `gjc models agy` stdout table into structured GjcModel rows."""
    models: list[GjcModel] = []
    in_provider_section = False
    header_seen = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if in_provider_section and header_seen:
                # End of Provider models table
                in_provider_section = False
            continue
        if line.lower().startswith("provider models"):
            in_provider_section = True
            header_seen = False
            continue
        if not in_provider_section:
            continue
        cols = re.split(r"\s{2,}", line)
        if not header_seen:
            if cols and cols[0].lower() == "provider":
                header_seen = True
            continue
        if len(cols) >= 6:
            models.append(
                GjcModel(
                    provider=cols[0],
                    model=cols[1],
                    context=cols[2],
                    max_out=cols[3],
                    thinking=cols[4],
                    images=cols[5],
                )
            )
        elif len(cols) >= 2:
            padded = cols + ["-"] * (6 - len(cols))
            models.append(
                GjcModel(
                    provider=padded[0],
                    model=padded[1],
                    context=padded[2],
                    max_out=padded[3],
                    thinking=padded[4],
                    images=padded[5],
                )
            )
    return models


def discover_gjc_agy_models(
    paths: AppPaths,
    env: Mapping[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[bool, list[GjcModel], str]:
    """Run `gjc models agy` and return (ok, agy_models, error_message)."""
    run_env = dict(env) if env is not None else dict(os.environ)
    try:
        proc = subprocess.run(
            [paths.gjc_bin, "models", "agy"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=run_env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, [], f"gjc models agy 실행 실패: {exc}"

    if proc.returncode != 0:
        err = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        return False, [], f"gjc models agy 오류 (exit {proc.returncode}): {err}"

    parsed = parse_gjc_models_output(proc.stdout or "")
    agy_only = [m for m in parsed if m.provider == "agy"]
    return True, agy_only, ""


def write_acp_shim(paths: AppPaths, slot: Slot) -> Path:
    """Create a silent chmod-700 shim script for `GJC_AGY_CLI_PATH` in API mode.

    Emits zero stdout/stderr output so ACP JSON-RPC stdio framing stays intact.
    """
    ensure_dir(paths.shims_dir, 0o700)
    shim_path = paths.shims_dir / f"{slot.name}-acp.sh"
    agy_q = shlex.quote(paths.agy_bin)
    settings_q = shlex.quote(str(slot.settings_path))
    script = f"#!/usr/bin/env bash\nexec {agy_q} --settings {settings_q} \"$@\"\n"
    atomic_write_text(shim_path, script, mode=0o700)
    return shim_path


def _has_flag(args: Sequence[str], flag: str) -> bool:
    prefix = flag + "="
    return any(a == flag or a.startswith(prefix) for a in args)


def build_slot_env(
    paths: AppPaths,
    slot: Slot,
    *,
    for_gjc: bool = False,
    agy_mode: str = "bridge",
    permission_mode: str | None = None,
    via_acp_shim: bool = False,
    model_override: str = "",
    mpreset_override: str = "",
    user_args: Sequence[str] = (),
    base_env: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[str], list[str]]:
    """Build isolated launch environment and extra CLI args for `agy` or `gjc`.

    Returns (env, extra_args, warnings). Raises ValueError on missing slot credentials.
    """
    env = dict(base_env if base_env is not None else os.environ)
    extra_args: list[str] = []
    warnings: list[str] = []

    resolved_agy_mode = (agy_mode or slot.gjc_agy_mode or "bridge").strip().lower()
    if resolved_agy_mode not in VALID_GJC_AGY_MODES:
        resolved_agy_mode = "bridge"

    resolved_perm = (permission_mode or slot.gjc_permission_mode or "").strip().lower()
    if resolved_perm and resolved_perm not in VALID_GJC_PERM_MODES:
        resolved_perm = "deny"

    if slot.mode == "api":
        key_val, key_err = slot_api_key_value(slot, env=env)
        if not key_val:
            raise ValueError(key_err)
        if ensure_api_settings_provider(slot.settings_path):
            warnings.append(
                f"api 슬롯 settings.json 에 '\"modelProvider\": \"gemini\"' 가 없어 재생성했습니다: {slot.settings_path}"
            )
        for k in CLEAN_AUTH_UNSET_KEYS:
            env.pop(k, None)
        env["GEMINI_API_KEY"] = key_val
        if slot.base_url:
            env["GOOGLE_GEMINI_BASE_URL"] = slot.base_url

        if for_gjc:
            if via_acp_shim:
                shim = write_acp_shim(paths, slot)
                env["GJC_AGY_CLI_PATH"] = str(shim)
            else:
                warnings.append(
                    "api 모드는 GEMINI_API_KEY 를 GJC 네이티브 'google' 프로바이더로 전달합니다 "
                    "(agy acp 에 --settings 를 넘기려면 --via-acp-shim 사용)."
                )
        else:
            if _has_flag(user_args, "--settings"):
                warnings.append(
                    "사용자 --settings 인자가 전달되어 슬롯 settings.json 을 생략합니다 "
                    "('modelProvider: gemini' 포함 여부를 확인하세요)."
                )
            else:
                extra_args.extend(["--settings", str(slot.settings_path)])

    elif slot.mode == "adc":
        adc_file = slot.resolved_adc_file
        if not adc_file.is_file() or adc_file.stat().st_size == 0:
            raise ValueError(
                f"'{slot.name}' 슬롯의 ADC 자격증명이 없습니다: {adc_file}\n"
                f"먼저 로그인하세요: agy-gjc-mgr login {slot.name}"
            )
        if global_settings_has_gemini_provider(paths):
            warnings.append(
                "전역 settings.json 에 '\"modelProvider\": \"gemini\"' 가 있어 ADC 인증과 충돌할 수 있습니다."
            )
        for k in CLEAN_AUTH_UNSET_KEYS:
            env.pop(k, None)
        env["AGY_ADC_AUTH"] = "true"
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(adc_file)
        env["CLOUDSDK_CONFIG"] = str(slot.gcloud_dir)
        if slot.gcp_project:
            env["GOOGLE_CLOUD_QUOTA_PROJECT"] = slot.gcp_project
            env["GOOGLE_CLOUD_PROJECT"] = slot.gcp_project
        if slot.gcp_location:
            env["GOOGLE_CLOUD_LOCATION"] = slot.gcp_location

        if not for_gjc and not _has_flag(user_args, "--settings") and slot.settings_path.is_file():
            extra_args.extend(["--settings", str(slot.settings_path)])

    else:  # oauth
        if global_settings_has_gemini_provider(paths):
            warnings.append(
                "전역 settings.json 에 '\"modelProvider\": \"gemini\"' 가 설정되어 있어 OAuth 대신 API 키를 요구할 수 있습니다."
            )
        for k in CLEAN_AUTH_UNSET_KEYS:
            env.pop(k, None)
        if not for_gjc and not _has_flag(user_args, "--settings") and slot.settings_path.is_file():
            extra_args.extend(["--settings", str(slot.settings_path)])

    env["AGY_ACCT_ACTIVE"] = slot.name
    env["AGY_ACCT_MODE"] = slot.mode
    env["AGY_GJC_SLOT"] = slot.name

    if for_gjc:
        env["GJC_AGY_MODE"] = resolved_agy_mode
        if resolved_perm:
            env["GJC_AGY_PERMISSION_MODE"] = resolved_perm
        if not via_acp_shim and paths.agy_bin != "agy" and "GJC_AGY_CLI_PATH" not in env:
            env["GJC_AGY_CLI_PATH"] = paths.agy_bin

        chosen_model = model_override or slot.gjc_model
        if chosen_model and not _has_flag(user_args, "--model"):
            extra_args.append(f"--model={chosen_model}")

        chosen_mpreset = mpreset_override or slot.gjc_mpreset
        if chosen_mpreset and not _has_flag(user_args, "--mpreset"):
            extra_args.append(f"--mpreset={chosen_mpreset}")

    return env, extra_args, warnings


def _safe_load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    if yaml is not None:
        try:
            loaded = yaml.safe_load(raw)
            return loaded if isinstance(loaded, dict) else {}
        except Exception:
            return {}
    return {}


def inspect_gjc_config(paths: AppPaths) -> dict[str, Any]:
    """Read-only inspection of GJC config.yml & models.yml (non-secret role/profile metadata only)."""
    cfg = _safe_load_yaml(paths.gjc_config_file)
    mdl = _safe_load_yaml(paths.gjc_models_file)

    default_profile = ""
    mp = cfg.get("modelProfile")
    if isinstance(mp, dict):
        default_profile = str(mp.get("default") or "")

    model_roles: dict[str, Any] = {}
    if isinstance(cfg.get("modelRoles"), dict):
        model_roles.update(cfg["modelRoles"])
    mb = mdl.get("modelBindings")
    if isinstance(mb, dict) and isinstance(mb.get("modelRoles"), dict):
        for k, v in mb["modelRoles"].items():
            model_roles.setdefault(str(k), v)

    agent_overrides: dict[str, Any] = {}
    task_cfg = cfg.get("task")
    if isinstance(task_cfg, dict) and isinstance(task_cfg.get("agentModelOverrides"), dict):
        agent_overrides.update(task_cfg["agentModelOverrides"])
    if isinstance(mb, dict) and isinstance(mb.get("agentModelOverrides"), dict):
        for k, v in mb["agentModelOverrides"].items():
            agent_overrides.setdefault(str(k), v)

    # Strictly extract ONLY required_providers and model_mapping — never providers/apiKey/headers.
    profiles: dict[str, dict[str, Any]] = {}
    raw_profiles = mdl.get("profiles")
    if isinstance(raw_profiles, dict):
        for pname, pval in raw_profiles.items():
            if not isinstance(pval, dict):
                continue
            req = pval.get("required_providers")
            mapping = pval.get("model_mapping")
            profiles[str(pname)] = {
                "required_providers": list(req) if isinstance(req, list) else [],
                "model_mapping": dict(mapping) if isinstance(mapping, dict) else {},
            }

    return {
        "config_exists": paths.gjc_config_file.is_file(),
        "models_exists": paths.gjc_models_file.is_file(),
        "default_profile": default_profile,
        "model_roles": model_roles,
        "agent_overrides": agent_overrides,
        "profiles": profiles,
    }


def render_profile_yaml(profile_name: str, preset: Mapping[str, Any]) -> str:
    req = ", ".join(str(p) for p in preset.get("required_providers", ["agy"]))
    lines = [
        "profiles:",
        f"  {profile_name}:",
        f"    required_providers: [{req}]",
        "    model_mapping:",
    ]
    for role, sel in (preset.get("model_mapping") or {}).items():
        lines.append(f"      {role}: {sel}")
    return "\n".join(lines) + "\n"


def render_interactive_model_cmds(preset: Mapping[str, Any]) -> list[str]:
    cmds: list[str] = []
    for role, sel in (preset.get("model_mapping") or {}).items():
        cmds.append(f"/model {role} {sel}")
    return cmds


def apply_gjc_profile(
    paths: AppPaths,
    preset_key: str,
    *,
    profile_name: str | None = None,
    dry_run: bool = False,
) -> tuple[bool, str]:
    """Safely add/update ONLY profiles.<profile_name> in ~/.gjc/agent/models.yml.

    NEVER edits ~/.gjc/agent/config.yml or modelProfile.default (preserving GJC ownership records).
    """
    if preset_key not in GJC_AGY_PRESETS:
        avail = ", ".join(sorted(GJC_AGY_PRESETS))
        return False, f"알 수 없는 프리셋: '{preset_key}' (사용 가능: {avail})"

    target_name = (profile_name or preset_key).strip()
    if not re.match(r"^[A-Za-z0-9._-]+$", target_name):
        return False, f"유효하지 않은 프로필 이름: '{target_name}'"

    preset = GJC_AGY_PRESETS[preset_key]
    models_path = paths.gjc_models_file

    if yaml is None:
        return False, "PyYAML 이 설치되어 있지 않아 models.yml 자동 편집을 중단합니다 (preview 출력을 수동 복사하세요)."

    existing_doc: dict[str, Any] = {}
    if models_path.is_file():
        try:
            raw = models_path.read_text(encoding="utf-8")
            parsed = yaml.safe_load(raw)
            if parsed is None:
                existing_doc = {}
            elif isinstance(parsed, dict):
                existing_doc = parsed
            else:
                return False, f"{models_path} 루트가 YAML 매핑이 아니므로 안전을 위해 수정하지 않습니다."
        except Exception as exc:
            return False, f"{models_path} YAML 파싱 실패로 수정 중단: {exc}"

    profiles_section = existing_doc.get("profiles")
    if profiles_section is None:
        profiles_section = {}
        existing_doc["profiles"] = profiles_section
    elif not isinstance(profiles_section, dict):
        return False, f"{models_path} 의 profiles 섹션이 매핑이 아니므로 수정하지 않습니다."

    profiles_section[target_name] = {
        "required_providers": list(preset["required_providers"]),
        "model_mapping": dict(preset["model_mapping"]),
    }

    dumped = yaml.safe_dump(existing_doc, sort_keys=False, allow_unicode=True)
    # Round-trip validation before touching disk.
    validated = yaml.safe_load(dumped)
    if not isinstance(validated, dict) or target_name not in (validated.get("profiles") or {}):
        return False, "생성된 YAML 검증 실패 — 파일을 변경하지 않았습니다."

    if dry_run:
        return True, (
            f"[dry-run] {models_path} 에 'profiles.{target_name}' 를 반영할 예정입니다.\n"
            + render_profile_yaml(target_name, preset)
            + f"활성화 명령: gjc --mpreset {target_name} (영구 기본값: gjc --mpreset {target_name} --default)"
        )

    backup_msg = ""
    if models_path.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = models_path.with_name(f"{models_path.name}.bak.{stamp}")
        shutil.copy2(models_path, backup_path)
        if not is_windows():
            try:
                os.chmod(backup_path, 0o600)
            except OSError:
                pass
        backup_msg = f" (백업: {backup_path})"

    atomic_write_text(models_path, dumped, mode=0o600)
    return True, (
        f"'{target_name}' 프로필을 {models_path} 에 안전하게 반영했습니다{backup_msg}.\n"
        f"※ config.yml 의 modelProfile.ownership 보호를 위해 기본값은 직접 수정하지 않았습니다.\n"
        f"활성화: gjc --mpreset {target_name}   (기본 프로필 고정: gjc --mpreset {target_name} --default)"
    )
