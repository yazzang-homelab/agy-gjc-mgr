# Notices & Anti-Ban Compliance

`agy-gjc-mgr` is an **unofficial third-party launcher and dashboard**. It is not
affiliated with, sponsored by, or endorsed by Google LLC or Gajae-Code maintainers.

## What it uses (documented, official interfaces only)

This tool contains no Google/Antigravity code and does not patch, hook, intercept,
or spoof `agy` or `gjc`. It exclusively invokes documented CLI commands, flags,
and environment variables:

- **`agy login --status` / `agy login [--no-browser]` / `agy logout`** — official
  cross-platform authentication status, sign-in, and sign-out subcommands (never
  reading OS Keyring secrets).
- **`agy usage --json`** — official quota reporting command.
- **`agy --settings <path>` + `"modelProvider": "gemini"` + `GEMINI_API_KEY`** —
  documented Gemini Developer API key mode.
- **`AGY_ADC_AUTH=true` + `GOOGLE_APPLICATION_CREDENTIALS` + `CLOUDSDK_CONFIG`** —
  documented Application Default Credentials (ADC) mode for Google Cloud / Enterprise.
- **`gjc` official ACP provider env vars (`GJC_AGY_MODE`, `GJC_AGY_PERMISSION_MODE`,
  `GJC_AGY_CLI_PATH`)** and **`gjc models agy`** — official Gajae-Code integration
  over `agy acp` stdio.
- **`~/.gemini/antigravity-cli/` & `~/.agents/skills/` & `~/.gjc/agent/skills/`** —
  kept at their default `$HOME` locations so sessions and skills are shared cleanly.
- **Windows fallback (`cmdkey.exe /list`)** — only used when an older `agy` binary
  does not support `agy login --status`; checks boolean presence of `gemini:antigravity`
  metadata only and never reads or copies secrets.

## Strict Anti-Ban & Terms of Service Policy

Google and Antigravity are trademarks of Google LLC.

`agy-gjc-mgr` **NEVER**:
1. Extracts, copies, exports, backs up, or swaps OS Keyring tokens (`gemini:antigravity`).
2. Modifies internal Antigravity state or identifiers (`installation_id`,
   `jetski_state.pbtxt`, `conversation_summaries.db`).
3. Pools multiple accounts, auto-rotates on 429/quota limits, or exposes an
   unauthorized OAuth `/v1` API proxy.
4. Directly edits GJC's `modelProfile.default` / `modelProfile.ownership` records in
   `~/.gjc/agent/config.yml`.

Personal `oauth` slots enforce running-process blocking, official logout verification,
switch cooldown confirmation, and signed-in email alignment checks. Complying with the
[Google Antigravity Terms of Service](https://antigravity.google/terms/) remains the
user's responsibility.
