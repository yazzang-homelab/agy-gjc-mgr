"""Interactive curses TUI dashboard and non-interactive snapshot renderer (CJK-width aware)."""

from __future__ import annotations

import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .config import (
    AppPaths,
    Slot,
    get_active_oauth,
    get_default_slot,
    list_slots,
    set_default_slot,
    slot_api_key_value,
)
from .doctor import DoctorReport, run_doctor
from .gjc import GjcModel, discover_gjc_agy_models, inspect_gjc_config
from .guard import AuthProbeResult, run_oauth_switch
from .quota import QuotaReport, fetch_quota, format_countdown, render_progress_bar

try:
    import curses
except ImportError:  # pragma: no cover - Windows without windows-curses
    curses = None  # type: ignore


def char_width(ch: str) -> int:
    if not ch:
        return 0
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    return 2 if ea in ("W", "F") else 1


def display_width(text: str) -> int:
    return sum(char_width(ch) for ch in text)


def truncate_display(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text
    if max_width == 1:
        return "…"
    out: list[str] = []
    used = 0
    limit = max_width - 1
    for ch in text:
        w = char_width(ch)
        if used + w > limit:
            break
        out.append(ch)
        used += w
    out.append("…")
    return "".join(out)


def pad_right(text: str, width: int) -> str:
    clipped = truncate_display(text, width)
    pad = max(0, width - display_width(clipped))
    return clipped + (" " * pad)


@dataclass
class LaunchRequest:
    target: str  # "gjc" | "agy"
    slot_name: str
    agy_mode: str = "bridge"
    permission_mode: str = "allow"


@dataclass
class DashboardState:
    paths: AppPaths
    doctor: DoctorReport
    slots: list[Slot] = field(default_factory=list)
    default_slot: str = ""
    active_oauth: str = ""
    quota: QuotaReport = field(default_factory=lambda: QuotaReport(ok=False))
    gjc_models: list[GjcModel] = field(default_factory=list)
    gjc_models_err: str = ""
    gjc_config: dict[str, Any] = field(default_factory=dict)
    selected_idx: int = 0
    active_tab: int = 0  # 0=Slots&Quota, 1=GJC Harness, 2=Health&Skills
    gjc_agy_mode: str = "bridge"
    gjc_perm_mode: str = "allow"
    status_msg: str = "준비됨 — [g] GJC 실행  [a/Enter] agy 실행  [s] 안전 OAuth 전환  [u] 쿼터 갱신  [q] 종료"

    @property
    def selected_slot(self) -> Slot | None:
        if not self.slots:
            return None
        idx = max(0, min(self.selected_idx, len(self.slots) - 1))
        return self.slots[idx]


def slot_auth_summary(slot: Slot, active_oauth: str, probe: AuthProbeResult) -> str:
    if slot.mode == "api":
        val, _ = slot_api_key_value(slot)
        src = "env" if slot.key_source == "env" else "file"
        return f"OK API({src})" if val else f"미설정({src})"
    if slot.mode == "adc":
        ok = slot.resolved_adc_file.is_file() and slot.resolved_adc_file.stat().st_size > 0
        return "OK ADC" if ok else "ADC 미인증"
    # oauth
    if active_oauth == slot.name:
        if probe.status == "present":
            if (
                slot.account_email
                and probe.email
                and probe.email.lower() != slot.account_email.lower()
            ):
                return f"⚠ 불일치({probe.email})"
            return f"OK {probe.email or '로그인됨'}"
        if probe.status == "absent":
            return "미로그인"
        return "? 활성(확인불가)"
    return f"대기 ({slot.account_email})" if slot.account_email else "대기"


def load_dashboard_state(
    paths: AppPaths,
    *,
    initial_tab: int = 0,
    fetch_live_quota: bool = True,
    fetch_gjc_models: bool = True,
) -> DashboardState:
    doc = run_doctor(paths)
    slots = list_slots(paths)
    def_slot = get_default_slot(paths)
    act_oauth = get_active_oauth(paths)

    selected_idx = 0
    if def_slot:
        for i, s in enumerate(slots):
            if s.name == def_slot:
                selected_idx = i
                break
    elif act_oauth:
        for i, s in enumerate(slots):
            if s.name == act_oauth:
                selected_idx = i
                break

    if fetch_live_quota:
        target_for_quota: str | None = None
        if slots:
            sel = slots[selected_idx]
            if sel.mode in ("adc", "api") or (sel.mode == "oauth" and (not act_oauth or act_oauth == sel.name)):
                target_for_quota = sel.name
        quota = fetch_quota(paths, slot_name=target_for_quota)
    else:
        quota = QuotaReport(ok=False, error="쿼터 미조회")

    gjc_models: list[GjcModel] = []
    gjc_err = ""
    if fetch_gjc_models:
        ok_m, gjc_models, gjc_err = discover_gjc_agy_models(paths)
        if not ok_m and not gjc_err:
            gjc_err = "gjc models agy 조회 실패"

    gjc_cfg = inspect_gjc_config(paths)
    return DashboardState(
        paths=paths,
        doctor=doc,
        slots=slots,
        default_slot=def_slot,
        active_oauth=act_oauth,
        quota=quota,
        gjc_models=gjc_models,
        gjc_models_err=gjc_err,
        gjc_config=gjc_cfg,
        selected_idx=selected_idx,
        active_tab=max(0, min(2, initial_tab)),
    )


def _box_line(text: str, inner_w: int) -> str:
    return f"│ {pad_right(text, inner_w)} │"


def render_snapshot(state: DashboardState, width: int = 92) -> str:
    """Render a clean, CJK-aligned plain-text snapshot of all 3 dashboard tabs."""
    w = max(64, width)
    inner = w - 4
    top = "┌" + "─" * (w - 2) + "┐"
    sep = "├" + "─" * (w - 2) + "┤"
    bot = "└" + "─" * (w - 2) + "┘"

    probe = state.doctor.auth_probe
    auth_txt = (
        f"Signed in ({probe.email or probe.source})"
        if probe.status == "present"
        else ("Signed out" if probe.status == "absent" else f"Unknown ({probe.source})")
    )
    lines: list[str] = [
        top,
        _box_line(
            f"agy-gjc-mgr v{__version__}  [Anti-Ban Shield ON]  "
            f"agy={state.doctor.agy_version or 'N/A'}  gjc={state.doctor.gjc_version or 'N/A'}",
            inner,
        ),
        _box_line(
            f"Auth: {auth_txt}  |  Active OAuth: {state.active_oauth or 'none'}  "
            f"|  Procs: {len(state.doctor.running_procs)}  |  GJC Mode: {state.gjc_agy_mode}",
            inner,
        ),
        sep,
        _box_line("[1] SLOTS & LIVE QUOTA", inner),
    ]

    if not state.slots:
        lines.append(_box_line("  (등록된 슬롯 없음 — 'agy-gjc-mgr add <name> --mode oauth|api|adc')", inner))
    else:
        hdr = (
            f"  {pad_right('SLOT', 14)} {pad_right('MODE', 6)} "
            f"{pad_right('AUTH / EMAIL', 28)} {pad_right('LAST', 11)} FLAGS"
        )
        lines.append(_box_line(hdr, inner))
        for i, s in enumerate(state.slots):
            marker = ">" if i == state.selected_idx else " "
            flags: list[str] = []
            if s.name == state.default_slot:
                flags.append("★def")
            if s.mode == "oauth" and s.name == state.active_oauth:
                flags.append("●oauth")
            auth_s = slot_auth_summary(s, state.active_oauth, probe)
            row = (
                f"{marker} {pad_right(s.name, 14)} {pad_right(s.mode, 6)} "
                f"{pad_right(auth_s, 28)} {pad_right(s.last_used or '-', 11)} {','.join(flags) or '-'}"
            )
            lines.append(_box_line(row, inner))

    lines.append(_box_line("  --- Live Quota (agy usage --json) ---", inner))
    if state.quota.ok and state.quota.groups:
        for grp in state.quota.groups:
            lines.append(_box_line(f"  {grp.name}", inner))
            for b in grp.buckets:
                bar = render_progress_bar(b.remaining_fraction, width=16, disabled=b.disabled)
                cd = format_countdown(b.reset_time) if b.reset_time else "-"
                wlabel = pad_right(b.window or b.id, 8)
                lines.append(_box_line(f"    {wlabel} {bar}  reset: {cd}", inner))
    elif state.quota.ok and state.quota.note:
        lines.append(_box_line(f"  {state.quota.note}", inner))
    else:
        lines.append(_box_line(f"  (쿼터 정보 없음: {state.quota.error or 'N/A'})", inner))

    lines.append(sep)
    lines.append(_box_line(f"[2] GJC HARNESS & AGY MODELS (GJC_AGY_MODE={state.gjc_agy_mode})", inner))
    if state.gjc_models:
        m_hdr = (
            f"  {pad_right('MODEL', 32)} {pad_right('CTX', 7)} "
            f"{pad_right('OUT', 6)} THINKING"
        )
        lines.append(_box_line(m_hdr, inner))
        for m in state.gjc_models:
            lines.append(
                _box_line(
                    f"  {pad_right(m.selector, 32)} {pad_right(m.context, 7)} "
                    f"{pad_right(m.max_out, 6)} {m.thinking}",
                    inner,
                )
            )
    else:
        lines.append(_box_line(f"  (모델 없음: {state.gjc_models_err or 'gjc models agy 결과 없음'})", inner))

    def_prof = state.gjc_config.get("default_profile") or "미설정"
    prof_names = ", ".join(sorted((state.gjc_config.get("profiles") or {}).keys())) or "없음"
    lines.append(_box_line(f"  GJC Default Profile: {def_prof}  |  Custom Profiles: {prof_names}", inner))

    lines.append(sep)
    lines.append(
        _box_line(
            f"[3] HEALTH DOCTOR (OK:{state.doctor.ok_count} WARN:{state.doctor.warn_count} FAIL:{state.doctor.fail_count}) & SKILLS",
            inner,
        )
    )
    for chk in state.doctor.checks:
        tag = {"ok": "[OK]  ", "warn": "[WARN]", "fail": "[FAIL]"}.get(chk.level, "[INFO]")
        lines.append(_box_line(f"  {tag} {chk.message}", inner))

    sk = state.doctor.skills_status
    agents_cnt = sk.agy_dirs[0].skill_count if sk.agy_dirs else 0
    gjc_cnt = sk.gjc_dir.skill_count if sk.gjc_dir else 0
    lines.append(
        _box_line(
            f"  Skills: ~/.agents/skills={agents_cnt}, ~/.claude/skills={sk.claude_direct_count}(synced:{sk.claude_synced_count}), ~/.gjc/agent/skills={gjc_cnt}",
            inner,
        )
    )
    lines.append(bot)
    return "\n".join(lines)


def _safe_addstr(stdscr: Any, y: int, x: int, text: str, attr: int = 0) -> None:
    max_y, max_x = stdscr.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x - 1:
        return
    avail = max_x - x - 1
    clipped = truncate_display(text, avail)
    try:
        stdscr.addstr(y, x, clipped, attr)
    except Exception:
        pass


def _curses_main(stdscr: Any, paths: AppPaths, initial_tab: int) -> LaunchRequest | None:
    curses.curs_set(0)
    stdscr.keypad(True)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_CYAN, -1)
    curses.init_pair(2, curses.COLOR_GREEN, -1)
    curses.init_pair(3, curses.COLOR_YELLOW, -1)
    curses.init_pair(4, curses.COLOR_RED, -1)
    curses.init_pair(5, curses.COLOR_BLACK, curses.COLOR_CYAN)

    state = load_dashboard_state(paths, initial_tab=initial_tab)

    while True:
        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()

        if max_y < 16 or max_x < 60:
            _safe_addstr(stdscr, 1, 2, f"터미널 크기가 너무 작습니다 ({max_x}x{max_y}, 최소 60x16).", curses.color_pair(3))
            _safe_addstr(stdscr, 3, 2, "창을 키우거나 'q' 로 종료하세요.", 0)
            stdscr.refresh()
            ch = stdscr.getch()
            if ch in (ord("q"), ord("Q"), 27):
                return None
            continue

        # Header
        hdr_title = (
            f" agy-gjc-mgr v{__version__}  [Anti-Ban Shield ON]  "
            f"agy:{state.doctor.agy_version or 'N/A'}  gjc:{state.doctor.gjc_version or 'N/A'} "
        )
        _safe_addstr(stdscr, 0, 0, pad_right(hdr_title, max_x - 1), curses.color_pair(5) | curses.A_BOLD)

        probe = state.doctor.auth_probe
        auth_s = (
            f"OAuth:{probe.email or 'signed-in'}"
            if probe.status == "present"
            else ("OAuth:signed-out" if probe.status == "absent" else "OAuth:unknown")
        )
        sub_line = (
            f" {auth_s} | Active:{state.active_oauth or '-'} | "
            f"Procs:{len(state.doctor.running_procs)} | "
            f"GJC:{state.gjc_agy_mode}/{state.gjc_perm_mode} "
        )
        _safe_addstr(stdscr, 1, 0, sub_line, curses.color_pair(1))

        # Tabs bar
        tabs = ["[1] Slots & Quota", "[2] GJC Harness & Models", "[3] Health & Skills"]
        tx = 1
        for idx, tlabel in enumerate(tabs):
            attr = (curses.color_pair(5) | curses.A_BOLD) if idx == state.active_tab else curses.A_DIM
            _safe_addstr(stdscr, 2, tx, f" {tlabel} ", attr)
            tx += display_width(tlabel) + 4
        _safe_addstr(stdscr, 3, 0, "─" * (max_x - 1), curses.color_pair(1))

        row = 4
        body_bottom = max_y - 3

        if state.active_tab == 0:
            _safe_addstr(stdscr, row, 1, "Account Slots (↑/↓ 선택, g: GJC 실행, a/Enter: agy 실행, s: OAuth 안전전환, d: 기본설정)", curses.A_BOLD)
            row += 1
            if not state.slots:
                _safe_addstr(stdscr, row, 2, "(등록된 슬롯 없음 — CLI에서 'agy-gjc-mgr add <name> --mode oauth|api|adc')", curses.color_pair(3))
                row += 2
            else:
                col_hdr = (
                    f"  {pad_right('SLOT', 14)} {pad_right('MODE', 6)} "
                    f"{pad_right('AUTH / EMAIL', 28)} {pad_right('LAST', 11)} FLAGS"
                )
                _safe_addstr(stdscr, row, 1, col_hdr, curses.A_UNDERLINE)
                row += 1
                max_slot_rows = max(3, (body_bottom - row) // 2)
                for i, s in enumerate(state.slots[:max_slot_rows]):
                    if row >= body_bottom - 5:
                        break
                    is_sel = i == state.selected_idx
                    flags: list[str] = []
                    if s.name == state.default_slot:
                        flags.append("★def")
                    if s.mode == "oauth" and s.name == state.active_oauth:
                        flags.append("●oauth")
                    auth_lbl = slot_auth_summary(s, state.active_oauth, probe)
                    line = (
                        f"{'>' if is_sel else ' '} {pad_right(s.name, 14)} {pad_right(s.mode, 6)} "
                        f"{pad_right(auth_lbl, 28)} {pad_right(s.last_used or '-', 11)} {','.join(flags) or '-'}"
                    )
                    attr = curses.A_REVERSE if is_sel else (curses.color_pair(4) if "불일치" in auth_lbl else 0)
                    _safe_addstr(stdscr, row, 1, line, attr)
                    row += 1
                row += 1

            # Quota section
            if row < body_bottom:
                _safe_addstr(stdscr, row, 1, "Live Quota (공식 agy usage --json — [u] 새로고침)", curses.A_BOLD | curses.color_pair(1))
                row += 1
                if state.quota.ok and state.quota.groups:
                    for grp in state.quota.groups:
                        if row >= body_bottom:
                            break
                        _safe_addstr(stdscr, row, 2, grp.name, curses.A_BOLD)
                        row += 1
                        for b in grp.buckets:
                            if row >= body_bottom:
                                break
                            bar = render_progress_bar(b.remaining_fraction, width=16, disabled=b.disabled)
                            cd = format_countdown(b.reset_time) if b.reset_time else "-"
                            wlabel = pad_right(b.window or b.id, 8)
                            color = (
                                curses.A_DIM
                                if b.disabled
                                else (
                                    curses.color_pair(2)
                                    if b.remaining_fraction >= 0.5
                                    else (curses.color_pair(3) if b.remaining_fraction >= 0.2 else curses.color_pair(4))
                                )
                            )
                            _safe_addstr(stdscr, row, 4, f"{wlabel} {bar}  reset: {cd}", color)
                            row += 1
                elif state.quota.ok and state.quota.note:
                    _safe_addstr(stdscr, row, 2, state.quota.note, curses.color_pair(2))
                else:
                    _safe_addstr(stdscr, row, 2, state.quota.error or "쿼터 정보 없음", curses.color_pair(3))

        elif state.active_tab == 1:
            _safe_addstr(
                stdscr,
                row,
                1,
                f"GJC Harness (GJC_AGY_MODE={state.gjc_agy_mode} [m 전환], PERM={state.gjc_perm_mode} [p 전환])",
                curses.A_BOLD | curses.color_pair(1),
            )
            row += 1
            if state.gjc_models:
                m_hdr = f"  {pad_right('MODEL', 32)} {pad_right('CTX', 7)} {pad_right('OUT', 6)} THINKING"
                _safe_addstr(stdscr, row, 1, m_hdr, curses.A_UNDERLINE)
                row += 1
                for m in state.gjc_models:
                    if row >= body_bottom - 4:
                        break
                    _safe_addstr(
                        stdscr,
                        row,
                        1,
                        f"  {pad_right(m.selector, 32)} {pad_right(m.context, 7)} {pad_right(m.max_out, 6)} {m.thinking}",
                    )
                    row += 1
            else:
                _safe_addstr(stdscr, row, 2, state.gjc_models_err or "발견된 agy 모델 없음", curses.color_pair(3))
                row += 1
            row += 1
            if row < body_bottom:
                def_prof = state.gjc_config.get("default_profile") or "미설정"
                profiles = state.gjc_config.get("profiles") or {}
                _safe_addstr(stdscr, row, 1, f"GJC Default Profile: {def_prof}  |  Custom Profiles: {', '.join(sorted(profiles)) or '없음'}", curses.A_BOLD)
                row += 1
                roles = state.gjc_config.get("model_roles") or {}
                if roles and row < body_bottom:
                    _safe_addstr(stdscr, row, 2, f"modelRoles: {roles}")
                    row += 1
                if row < body_bottom:
                    _safe_addstr(stdscr, row, 2, "프리셋 설치: agy-gjc-mgr gjc-profile apply agy-balanced  (또는 agy-gemini-only)", curses.color_pair(2))

        else:
            _safe_addstr(
                stdscr,
                row,
                1,
                f"Health & Anti-Ban Doctor (OK:{state.doctor.ok_count} WARN:{state.doctor.warn_count} FAIL:{state.doctor.fail_count})",
                curses.A_BOLD | curses.color_pair(1),
            )
            row += 1
            for chk in state.doctor.checks:
                if row >= body_bottom - 3:
                    break
                if chk.level == "ok":
                    tag, attr = "[OK]  ", curses.color_pair(2)
                elif chk.level == "warn":
                    tag, attr = "[WARN]", curses.color_pair(3)
                else:
                    tag, attr = "[FAIL]", curses.color_pair(4) | curses.A_BOLD
                _safe_addstr(stdscr, row, 2, f"{tag} {chk.message}", attr)
                row += 1
            row += 1
            if row < body_bottom:
                sk = state.doctor.skills_status
                agents_cnt = sk.agy_dirs[0].skill_count if sk.agy_dirs else 0
                gjc_cnt = sk.gjc_dir.skill_count if sk.gjc_dir else 0
                _safe_addstr(
                    stdscr,
                    row,
                    1,
                    f"Skills: ~/.agents/skills={agents_cnt} | ~/.claude/skills={sk.claude_direct_count}(synced:{sk.claude_synced_count}) | ~/.gjc/agent/skills={gjc_cnt}",
                    curses.color_pair(1),
                )

        # Footer / status bar
        _safe_addstr(stdscr, max_y - 2, 0, "─" * (max_x - 1), curses.color_pair(1))
        _safe_addstr(stdscr, max_y - 1, 0, pad_right(" " + state.status_msg, max_x - 1), curses.color_pair(5))
        stdscr.refresh()

        ch = stdscr.getch()
        if ch in (ord("q"), ord("Q"), 27):
            return None
        elif ch == ord("1"):
            state.active_tab = 0
        elif ch == ord("2"):
            state.active_tab = 1
        elif ch == ord("3"):
            state.active_tab = 2
        elif ch == 9:  # Tab
            state.active_tab = (state.active_tab + 1) % 3
        elif ch in (curses.KEY_UP, ord("k")):
            if state.slots:
                state.selected_idx = (state.selected_idx - 1) % len(state.slots)
        elif ch in (curses.KEY_DOWN, ord("j")):
            if state.slots:
                state.selected_idx = (state.selected_idx + 1) % len(state.slots)
        elif ch in (ord("m"), ord("M")):
            state.gjc_agy_mode = "agent" if state.gjc_agy_mode == "bridge" else "bridge"
            state.status_msg = f"GJC_AGY_MODE 변경됨: {state.gjc_agy_mode}"
        elif ch in (ord("p"), ord("P")):
            state.gjc_perm_mode = "deny" if state.gjc_perm_mode == "allow" else "allow"
            state.status_msg = f"GJC_AGY_PERMISSION_MODE 변경됨: {state.gjc_perm_mode}"
        elif ch in (ord("d"), ord("D")):
            sel = state.selected_slot
            if sel:
                set_default_slot(paths, sel.name)
                state.default_slot = sel.name
                state.status_msg = f"기본 슬롯 설정됨: {sel.name}"
        elif ch in (ord("s"), ord("S")):
            sel = state.selected_slot
            if not sel:
                state.status_msg = "전환할 슬롯이 없습니다."
            else:
                res = run_oauth_switch(paths, sel, force=False, interactive=False)
                if res.ok:
                    state.active_oauth = get_active_oauth(paths)
                    state.status_msg = res.messages[0] if res.messages else f"전환됨: {sel.name}"
                else:
                    first_err = res.messages[0] if res.messages else "안전 가드에 의해 차단됨"
                    state.status_msg = f"[차단] {first_err}"
        elif ch in (ord("u"), ord("U")):
            sel = state.selected_slot
            state.quota = fetch_quota(paths, slot_name=sel.name if sel else None)
            state.status_msg = "라이브 쿼터 갱신 완료." if state.quota.ok else f"쿼터 오류: {state.quota.error}"
        elif ch in (ord("r"), ord("R")):
            prev_tab = state.active_tab
            prev_mode = state.gjc_agy_mode
            prev_perm = state.gjc_perm_mode
            state = load_dashboard_state(paths, initial_tab=prev_tab)
            state.gjc_agy_mode = prev_mode
            state.gjc_perm_mode = prev_perm
            state.status_msg = "전체 상태 새로고침 완료."
        elif ch in (ord("g"), ord("G")):
            sel = state.selected_slot
            return LaunchRequest(
                target="gjc",
                slot_name=sel.name if sel else "",
                agy_mode=state.gjc_agy_mode,
                permission_mode=state.gjc_perm_mode,
            )
        elif ch in (ord("a"), ord("A"), 10, 13, curses.KEY_ENTER):
            sel = state.selected_slot
            if sel:
                return LaunchRequest(target="agy", slot_name=sel.name)
            state.status_msg = "실행할 슬롯을 먼저 추가하세요: agy-gjc-mgr add <name> --mode oauth"


def run_tui(paths: AppPaths, initial_tab: int = 0) -> LaunchRequest | None:
    if curses is None or not (sys.stdin.isatty() and sys.stdout.isatty()):
        state = load_dashboard_state(paths, initial_tab=initial_tab)
        print(render_snapshot(state))
        return None
    return curses.wrapper(_curses_main, paths, initial_tab)
