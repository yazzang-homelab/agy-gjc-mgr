# agy-gjc-mgr

**English** | [한국어](README.ko.md)

A strictly ToS-compliant, Anti-Ban multi-profile manager, **Gajae-Code (`gjc`)** harness launcher, and interactive TUI dashboard for **Google Antigravity CLI (`agy`)**.

Built on the Anti-Ban principles of [`yazzang-homelab/agy-acct`](https://github.com/yazzang-homelab/agy-acct) with full `~/.agy-accounts` layout compatibility, cross-platform `agy v1.5.30+` auth verification (`agy login --status`, `agy logout`, `--no-browser`), first-class `gjc` + `agy acp` integration (`bridge` & `agent` modes), unified skills linking, and a zero-dependency Python `curses` dashboard.

> **Unofficial third-party tool.** Not affiliated with or endorsed by Google LLC or Gajae-Code.
> Uses only documented official CLI flags and environment variables. See [`NOTICE.md`](NOTICE.md).

## Anti-Ban Principles
- **Zero OS Keyring tampering**: never reads, exports, copies, or swaps `gemini:antigravity` tokens.
- **Zero internal state modification**: never touches `installation_id`, `jetski_state.pbtxt`, or `conversation_summaries.db`.
- **Zero account pooling / 429 rotation / OAuth `/v1` proxying**.
- **4-Layer OAuth Guard**: running `agy`/`agy acp`/`antigravity` process check, cross-platform `agy login --status` logout check, switch cooldown (`AGY_OAUTH_COOLDOWN_SEC=3600`), and `ACCOUNT_EMAIL` alignment check.

## Install

Requires Python 3.10+ (zero external runtime dependencies).

```bash
git clone https://github.com/yazzang-homelab/agy-gjc-mgr.git
cd agy-gjc-mgr
./install.sh
```

Installs `~/.local/bin/agy-gjc-mgr` and short alias `~/.local/bin/agm`.

## Quick Start

```bash
agm doctor                             # Diagnostics (agy, gjc, ACP, auth alignment, hygiene)
agm                                    # Launch interactive TUI dashboard
agm tui --snapshot                     # Non-interactive snapshot render
agm gjc personal                       # Launch GJC harness + agy model (bridge mode)
agm gjc personal --agy-mode agent      # Launch GJC in native agy agent mode
agm gjc-models                         # List live agy models discovered by GJC
agm gjc-profile presets                # Show curated agy role presets for GJC
agm usage                              # Live quota bars via official `agy usage --json`
agm skills status                      # Unified skills status (agy / claude / gjc)
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```
