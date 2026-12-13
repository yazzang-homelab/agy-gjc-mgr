"""Unified skills sharing manager across Antigravity (~/.agents/skills), Claude, and GJC."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .config import AppPaths


@dataclass
class SkillDirInfo:
    path: Path
    exists: bool
    skill_count: int = 0
    claude_links: int = 0
    agents_links: int = 0


@dataclass
class SkillsStatus:
    agy_dirs: list[SkillDirInfo] = field(default_factory=list)
    gemini_md_exists: bool = False
    mcp_config_exists: bool = False
    claude_dir_exists: bool = False
    claude_direct_count: int = 0
    claude_synced_count: int = 0
    claude_synced_bucket: str = ""
    gjc_dir: SkillDirInfo | None = None


def _count_skill_dirs(root: Path) -> int:
    if not root.is_dir():
        return 0
    cnt = 0
    try:
        for entry in root.iterdir():
            if entry.is_dir() and (entry / "SKILL.md").is_file():
                cnt += 1
    except OSError:
        return 0
    return cnt


def _count_links_pointing_under(root: Path, source_root: Path) -> int:
    if not root.is_dir() or not source_root.is_dir():
        return 0
    try:
        src_abs = source_root.resolve()
    except OSError:
        src_abs = source_root
    cnt = 0
    try:
        for entry in root.iterdir():
            if not entry.is_symlink():
                continue
            try:
                target = entry.resolve()
                target.relative_to(src_abs)
                cnt += 1
            except (OSError, ValueError):
                continue
    except OSError:
        return 0
    return cnt


def find_newest_synced_bucket(claude_skills_dir: Path) -> Path | None:
    synced_root = claude_skills_dir / "synced"
    if not synced_root.is_dir():
        return None
    try:
        buckets = sorted(
            (p for p in synced_root.iterdir() if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    for b in buckets:
        if _count_skill_dirs(b) > 0:
            return b
    return None


def get_skills_status(paths: AppPaths) -> SkillsStatus:
    st = SkillsStatus(
        gemini_md_exists=(paths.gemini_dir / "GEMINI.md").is_file(),
        mcp_config_exists=(paths.gemini_dir / "config" / "mcp_config.json").is_file(),
        claude_dir_exists=paths.claude_skills_dir.is_dir(),
    )
    for d in (
        paths.agents_skills_dir,
        paths.gemini_dir / "skills",
        paths.gemini_dir / "config" / "skills",
        paths.agy_data_dir / "skills",
    ):
        st.agy_dirs.append(
            SkillDirInfo(
                path=d,
                exists=d.is_dir(),
                skill_count=_count_skill_dirs(d),
                claude_links=_count_links_pointing_under(d, paths.claude_skills_dir),
            )
        )

    if paths.claude_skills_dir.is_dir():
        st.claude_direct_count = _count_skill_dirs(paths.claude_skills_dir)
        bucket = find_newest_synced_bucket(paths.claude_skills_dir)
        if bucket is not None:
            st.claude_synced_bucket = str(bucket)
            st.claude_synced_count = _count_skill_dirs(bucket)

    st.gjc_dir = SkillDirInfo(
        path=paths.gjc_skills_dir,
        exists=paths.gjc_skills_dir.is_dir(),
        skill_count=_count_skill_dirs(paths.gjc_skills_dir),
        claude_links=_count_links_pointing_under(paths.gjc_skills_dir, paths.claude_skills_dir),
        agents_links=_count_links_pointing_under(paths.gjc_skills_dir, paths.agents_skills_dir),
    )
    return st


def _link_one_skill(src: Path, dest_root: Path) -> tuple[str, str]:
    """Returns (status, message) where status in {'linked', 'skipped', 'error'}."""
    lnk = dest_root / src.name
    if lnk.is_symlink():
        try:
            if lnk.resolve() == src.resolve():
                return "skipped", ""
        except OSError:
            pass
        return "skipped", f"건너뜀 (다른 대상 심링크 존재): {lnk}"
    if lnk.exists():
        return "skipped", f"건너뜀 (기존 네이티브 스킬 보호): {lnk}"
    try:
        os.symlink(src, lnk, target_is_directory=True)
    except OSError as exc:
        return "error", f"심링크 생성 실패: {lnk} ({exc})"
    if not lnk.is_symlink():
        return "error", f"심링크 검증 실패: {lnk}"
    return "linked", f"스킬 연결: {lnk} → {src}"


def _link_from_dir(
    src_root: Path,
    dest_root: Path,
    *,
    include_synced: bool = False,
    skip_names: frozenset[str] = frozenset(),
) -> tuple[int, int, list[str]]:
    """Returns (linked_count, skipped_count, log_messages)."""
    msgs: list[str] = []
    if not src_root.is_dir():
        msgs.append(f"원본 스킬 폴더가 없습니다: {src_root}")
        return 0, 0, msgs

    dest_root.mkdir(parents=True, exist_ok=True)
    linked = 0
    skipped = 0

    for entry in sorted(src_root.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name in skip_names:
            continue
        if not (entry / "SKILL.md").is_file():
            continue
        st, msg = _link_one_skill(entry, dest_root)
        if msg:
            msgs.append(msg)
        if st == "linked":
            linked += 1
        elif st == "skipped":
            skipped += 1
        else:
            return linked, skipped, msgs

    if include_synced:
        bucket = find_newest_synced_bucket(src_root)
        if bucket is not None:
            for entry in sorted(bucket.iterdir(), key=lambda p: p.name.lower()):
                if not entry.is_dir() or not (entry / "SKILL.md").is_file():
                    continue
                st, msg = _link_one_skill(entry, dest_root)
                if msg:
                    msgs.append(msg)
                if st == "linked":
                    linked += 1
                elif st == "skipped":
                    skipped += 1
                else:
                    return linked, skipped, msgs
        else:
            msgs.append(f"synced 버킷에 유효한 스킬이 없습니다: {src_root / 'synced'}")

    return linked, skipped, msgs


def _unlink_pointing_under(dest_root: Path, src_root: Path) -> tuple[int, list[str]]:
    msgs: list[str] = []
    if not dest_root.is_dir():
        msgs.append(f"대상 폴더가 없습니다: {dest_root}")
        return 0, msgs
    if not src_root.is_dir():
        msgs.append(f"원본 폴더가 없습니다: {src_root}")
        return 0, msgs

    src_abs = src_root.resolve()
    removed = 0
    for item in sorted(dest_root.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_symlink():
            continue
        try:
            target = item.resolve()
            target.relative_to(src_abs)
        except (OSError, ValueError):
            continue
        item.unlink()
        removed += 1
        msgs.append(f"연결 해제: {item}")
    return removed, msgs


def link_claude_to_agents(paths: AppPaths, include_synced: bool = False) -> tuple[int, int, list[str]]:
    return _link_from_dir(
        paths.claude_skills_dir,
        paths.agents_skills_dir,
        include_synced=include_synced,
        skip_names=frozenset({"synced"}),
    )


def unlink_claude_from_agents(paths: AppPaths) -> tuple[int, list[str]]:
    return _unlink_pointing_under(paths.agents_skills_dir, paths.claude_skills_dir)


def link_to_gjc(
    paths: AppPaths,
    *,
    source: str = "agents",
    include_synced: bool = False,
) -> tuple[int, int, list[str]]:
    if source == "claude":
        return _link_from_dir(
            paths.claude_skills_dir,
            paths.gjc_skills_dir,
            include_synced=include_synced,
            skip_names=frozenset({"synced"}),
        )
    return _link_from_dir(
        paths.agents_skills_dir,
        paths.gjc_skills_dir,
        include_synced=False,
    )


def unlink_from_gjc(paths: AppPaths, *, source: str = "all") -> tuple[int, list[str]]:
    total_removed = 0
    all_msgs: list[str] = []
    if source in ("all", "agents"):
        r, m = _unlink_pointing_under(paths.gjc_skills_dir, paths.agents_skills_dir)
        total_removed += r
        all_msgs.extend(m)
    if source in ("all", "claude"):
        r, m = _unlink_pointing_under(paths.gjc_skills_dir, paths.claude_skills_dir)
        total_removed += r
        all_msgs.extend(m)
    return total_removed, all_msgs
