"""Configuration paths, slot storage, settings.json helpers, and secret hygiene."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping

RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "list",
        "ls",
        "status",
        "usage",
        "add",
        "login",
        "logout",
        "switch",
        "mark-oauth",
        "rm",
        "remove",
        "default",
        "skills",
        "doctor",
        "prompt",
        "completion",
        "which",
        "gjc",
        "gjc-models",
        "gjc-profile",
        "agy",
        "tui",
        "dashboard",
        "_acp-shim",
        "help",
        "-h",
        "--help",
        "--version",
        "-V",
    }
)

VALID_MODES: frozenset[str] = frozenset({"oauth", "api", "adc"})
SLOT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
API_KEY_LEAK_RE = re.compile(r"AIza[0-9A-Za-z_-]{20,}")


def is_windows() -> bool:
    return os.name == "nt"


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


@dataclass(frozen=True)
class AppPaths:
    accounts_dir: Path
    agy_data_dir: Path
    gemini_dir: Path
    agents_skills_dir: Path
    claude_skills_dir: Path
    gjc_dir: Path
    agy_bin: str
    gjc_bin: str
    oauth_cooldown_sec: int

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AppPaths":
        e = env if env is not None else os.environ
        home = Path(e.get("HOME") or Path.home()).expanduser()
        return cls(
            accounts_dir=Path(e.get("AGY_ACCOUNTS_DIR") or (home / ".agy-accounts")).expanduser(),
            agy_data_dir=Path(e.get("AGY_DATA_DIR") or (home / ".gemini" / "antigravity-cli")).expanduser(),
            gemini_dir=Path(e.get("GEMINI_DIR") or (home / ".gemini")).expanduser(),
            agents_skills_dir=Path(e.get("AGY_AGENTS_SKILLS_DIR") or (home / ".agents" / "skills")).expanduser(),
            claude_skills_dir=Path(e.get("CLAUDE_SKILLS_DIR") or (home / ".claude" / "skills")).expanduser(),
            gjc_dir=Path(e.get("GJC_CODING_AGENT_DIR") or (home / ".gjc" / "agent")).expanduser(),
            agy_bin=(e.get("AGY_ACCT_BIN") or "agy").strip() or "agy",
            gjc_bin=(e.get("GJC_BIN") or "gjc").strip() or "gjc",
            oauth_cooldown_sec=max(0, _parse_int(e.get("AGY_OAUTH_COOLDOWN_SEC"), 3600)),
        )

    @property
    def default_file(self) -> Path:
        return self.accounts_dir / ".default"

    @property
    def active_oauth_file(self) -> Path:
        return self.accounts_dir / ".active-oauth"

    @property
    def last_oauth_switch_file(self) -> Path:
        return self.accounts_dir / ".last-oauth-switch"

    @property
    def shims_dir(self) -> Path:
        return self.accounts_dir / ".shims"

    @property
    def gjc_skills_dir(self) -> Path:
        return self.gjc_dir / "skills"

    @property
    def gjc_config_file(self) -> Path:
        return self.gjc_dir / "config.yml"

    @property
    def gjc_models_file(self) -> Path:
        return self.gjc_dir / "models.yml"


def ensure_dir(path: Path, mode: int = 0o700) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if not is_windows():
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    ensure_dir(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        if not is_windows():
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def valid_slot_name(name: str) -> tuple[bool, str]:
    if not name or name.startswith("-") or not SLOT_NAME_RE.match(name):
        return False, f"잘못된 슬롯 이름: '{name}' (영문/숫자/._- 만 허용, '-'로 시작 불가)"
    if name in RESERVED_NAMES:
        return False, f"예약된 명령 이름은 슬롯 이름으로 사용할 수 없습니다: '{name}'"
    return True, ""


def is_valid_env_name(name: str) -> bool:
    return bool(name and ENV_NAME_RE.match(name))


def read_conf(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.is_file():
        return data
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return data
    for line in raw.splitlines():
        line = line.rstrip("\r")
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k:
            data[k] = v
    return data


def write_conf(path: Path, data: Mapping[str, str]) -> None:
    lines: list[str] = []
    for k, v in data.items():
        clean_k = k.strip()
        if not clean_k:
            continue
        clean_v = str(v).replace("\r", "").replace("\n", "")
        lines.append(f"{clean_k}={clean_v}")
    atomic_write_text(path, "\n".join(lines) + ("\n" if lines else ""), mode=0o600)


def write_conf_key(path: Path, key: str, value: str) -> None:
    data = read_conf(path)
    data[key] = str(value).replace("\r", "").replace("\n", "")
    write_conf(path, data)


@dataclass
class Slot:
    name: str
    path: Path
    mode: str = "oauth"
    label: str = ""
    account_email: str = ""
    key_source: str = "file"
    key_env: str = ""
    base_url: str = ""
    gcp_project: str = ""
    gcp_location: str = ""
    adc_file: str = ""
    model: str = ""
    theme: str = ""
    gjc_model: str = ""
    gjc_mpreset: str = ""
    gjc_agy_mode: str = ""
    gjc_permission_mode: str = ""
    created_at: str = ""
    last_used: str = ""

    @property
    def conf_path(self) -> Path:
        return self.path / "slot.conf"

    @property
    def settings_path(self) -> Path:
        return self.path / "settings.json"

    @property
    def api_key_path(self) -> Path:
        return self.path / "api.key"

    @property
    def gcloud_dir(self) -> Path:
        return self.path / "gcloud"

    @property
    def resolved_adc_file(self) -> Path:
        if self.adc_file:
            return Path(self.adc_file).expanduser()
        return self.gcloud_dir / "application_default_credentials.json"


def load_slot(paths: AppPaths, name: str) -> Slot | None:
    ok, _ = valid_slot_name(name)
    if not ok:
        return None
    slot_dir = paths.accounts_dir / name
    if not slot_dir.is_dir():
        return None
    conf = read_conf(slot_dir / "slot.conf")
    mode = conf.get("MODE", "oauth").strip().lower() or "oauth"
    if mode not in VALID_MODES:
        mode = "oauth"
    return Slot(
        name=name,
        path=slot_dir,
        mode=mode,
        label=conf.get("LABEL", ""),
        account_email=conf.get("ACCOUNT_EMAIL", ""),
        key_source=conf.get("KEY_SOURCE", "file") or "file",
        key_env=conf.get("KEY_ENV", ""),
        base_url=conf.get("BASE_URL", ""),
        gcp_project=conf.get("GCP_PROJECT", ""),
        gcp_location=conf.get("GCP_LOCATION", ""),
        adc_file=conf.get("ADC_FILE", ""),
        model=conf.get("MODEL", ""),
        theme=conf.get("THEME", ""),
        gjc_model=conf.get("GJC_MODEL", ""),
        gjc_mpreset=conf.get("GJC_MPRESET", ""),
        gjc_agy_mode=conf.get("GJC_AGY_MODE", ""),
        gjc_permission_mode=conf.get("GJC_PERMISSION_MODE", ""),
        created_at=conf.get("CREATED_AT", ""),
        last_used=conf.get("LAST_USED", ""),
    )


def list_slots(paths: AppPaths) -> list[Slot]:
    if not paths.accounts_dir.is_dir():
        return []
    slots: list[Slot] = []
    for entry in sorted(paths.accounts_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        slot = load_slot(paths, entry.name)
        if slot is not None:
            slots.append(slot)
    return slots


def write_api_settings(path: Path, model: str = "", theme: str = "") -> None:
    obj: dict[str, str] = {"modelProvider": "gemini"}
    if model:
        obj["model"] = model
    if theme:
        obj["colorScheme"] = theme
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n", mode=0o600)


def write_optional_settings(path: Path, model: str = "", theme: str = "") -> None:
    if not model and not theme:
        return
    obj: dict[str, str] = {}
    if model:
        obj["model"] = model
    if theme:
        obj["colorScheme"] = theme
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n", mode=0o600)


def ensure_api_settings_provider(path: Path) -> bool:
    """Ensure api slot settings.json declares modelProvider=gemini. Returns True if rewritten."""
    if path.is_file():
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and obj.get("modelProvider") == "gemini":
                return False
        except (OSError, json.JSONDecodeError):
            pass
    write_api_settings(path)
    return True


def global_settings_has_gemini_provider(paths: AppPaths) -> bool:
    gs = paths.agy_data_dir / "settings.json"
    if not gs.is_file():
        return False
    try:
        obj = json.loads(gs.read_text(encoding="utf-8"))
        return isinstance(obj, dict) and obj.get("modelProvider") == "gemini"
    except (OSError, json.JSONDecodeError):
        try:
            raw = gs.read_text(encoding="utf-8", errors="replace")
            return bool(re.search(r'"modelProvider"\s*:\s*"gemini"', raw))
        except OSError:
            return False


def create_slot(
    paths: AppPaths,
    name: str,
    mode: str,
    *,
    label: str = "",
    account_email: str = "",
    key_source: str = "file",
    key_env: str = "",
    base_url: str = "",
    gcp_project: str = "",
    gcp_location: str = "",
    model: str = "",
    theme: str = "",
    gjc_model: str = "",
    gjc_mpreset: str = "",
    gjc_agy_mode: str = "",
    gjc_permission_mode: str = "",
) -> Slot:
    ok, err_msg = valid_slot_name(name)
    if not ok:
        raise ValueError(err_msg)
    if mode not in VALID_MODES:
        raise ValueError(f"지원하지 않는 모드: '{mode}' (oauth | api | adc)")
    if mode == "api" and key_source == "env" and not is_valid_env_name(key_env):
        raise ValueError(f"유효하지 않은 환경변수 이름: '{key_env}'")

    ensure_dir(paths.accounts_dir, 0o700)
    slot_dir = paths.accounts_dir / name
    if slot_dir.exists():
        raise FileExistsError(f"이미 존재하는 계정 슬롯: {name}")

    ensure_dir(slot_dir, 0o700)
    conf_data: dict[str, str] = {
        "MODE": mode,
        "CREATED_AT": date.today().isoformat(),
    }
    if label:
        conf_data["LABEL"] = label
    if account_email:
        conf_data["ACCOUNT_EMAIL"] = account_email
    if model:
        conf_data["MODEL"] = model
    if theme:
        conf_data["THEME"] = theme
    if gjc_model:
        conf_data["GJC_MODEL"] = gjc_model
    if gjc_mpreset:
        conf_data["GJC_MPRESET"] = gjc_mpreset
    if gjc_agy_mode:
        conf_data["GJC_AGY_MODE"] = gjc_agy_mode
    if gjc_permission_mode:
        conf_data["GJC_PERMISSION_MODE"] = gjc_permission_mode

    if mode == "api":
        conf_data["KEY_SOURCE"] = key_source or "file"
        if key_env:
            conf_data["KEY_ENV"] = key_env
        if base_url:
            conf_data["BASE_URL"] = base_url
        write_api_settings(slot_dir / "settings.json", model=model, theme=theme)
    elif mode == "adc":
        ensure_dir(slot_dir / "gcloud", 0o700)
        if gcp_project:
            conf_data["GCP_PROJECT"] = gcp_project
        if gcp_location:
            conf_data["GCP_LOCATION"] = gcp_location
        write_optional_settings(slot_dir / "settings.json", model=model, theme=theme)
    else:
        write_optional_settings(slot_dir / "settings.json", model=model, theme=theme)

    write_conf(slot_dir / "slot.conf", conf_data)
    slot = load_slot(paths, name)
    assert slot is not None
    return slot


def remove_slot(paths: AppPaths, name: str) -> None:
    slot = load_slot(paths, name)
    if slot is None:
        raise FileNotFoundError(f"등록되지 않은 계정 슬롯: {name}")
    shutil.rmtree(slot.path)
    if get_default_slot(paths) == name:
        set_default_slot(paths, None)
    if get_active_oauth(paths) == name:
        set_active_oauth(paths, None)
    shim_file = paths.shims_dir / f"{name}-acp.sh"
    if shim_file.exists():
        try:
            shim_file.unlink()
        except OSError:
            pass


def _read_single_line(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def get_default_slot(paths: AppPaths) -> str:
    return _read_single_line(paths.default_file)


def set_default_slot(paths: AppPaths, name: str | None) -> None:
    if not name:
        paths.default_file.unlink(missing_ok=True)
        return
    ensure_dir(paths.accounts_dir, 0o700)
    atomic_write_text(paths.default_file, name + "\n", mode=0o600)


def get_active_oauth(paths: AppPaths) -> str:
    return _read_single_line(paths.active_oauth_file)


def set_active_oauth(paths: AppPaths, name: str | None) -> None:
    if not name:
        paths.active_oauth_file.unlink(missing_ok=True)
        return
    ensure_dir(paths.accounts_dir, 0o700)
    atomic_write_text(paths.active_oauth_file, name + "\n", mode=0o600)


def get_last_oauth_switch(paths: AppPaths) -> int | None:
    raw = _read_single_line(paths.last_oauth_switch_file)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def set_last_oauth_switch(paths: AppPaths, timestamp: int) -> None:
    ensure_dir(paths.accounts_dir, 0o700)
    atomic_write_text(paths.last_oauth_switch_file, f"{int(timestamp)}\n", mode=0o600)


def slot_api_key_value(slot: Slot, env: Mapping[str, str] | None = None) -> tuple[str | None, str]:
    """Return (api_key_value_or_None, error_message)."""
    e = env if env is not None else os.environ
    if slot.key_source == "env":
        if not is_valid_env_name(slot.key_env):
            return None, f"유효하지 않은 KEY_ENV 설정: {slot.conf_path}"
        val = e.get(slot.key_env, "").strip()
        if not val:
            return None, f"환경변수 '{slot.key_env}'가 비어 있습니다. export {slot.key_env}=\"...\" 후 실행하세요."
        return val, ""
    if not slot.api_key_path.is_file():
        return None, f"'{slot.name}' 슬롯의 API 키가 없습니다. 먼저 등록하세요: agy-gjc-mgr login {slot.name}"
    try:
        val = slot.api_key_path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        val = ""
    if not val:
        return None, f"'{slot.api_key_path}'가 비어 있습니다."
    return val, ""


def has_leaked_api_key(slot_conf_path: Path) -> bool:
    if not slot_conf_path.is_file():
        return False
    try:
        raw = slot_conf_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(API_KEY_LEAK_RE.search(raw))


def check_key_file_permissions(api_key_path: Path) -> tuple[bool, str]:
    """Returns (is_secure, octal_mode_str)."""
    if is_windows() or not api_key_path.is_file():
        return True, ""
    try:
        mode = stat.S_IMODE(api_key_path.stat().st_mode)
    except OSError:
        return True, ""
    oct_str = f"{mode:03o}"
    return (mode in (0o600, 0o400)), oct_str


def touch_last_used(slot: Slot) -> None:
    write_conf_key(slot.conf_path, "LAST_USED", date.today().isoformat())
