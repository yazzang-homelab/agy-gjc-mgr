#!/usr/bin/env bash
#
# agy-gjc-mgr 로컬 설치 스크립트.
#   - 기본 PREFIX: ~/.local/bin (sudo 불필요, PREFIX 환경변수로 변경 가능)
#   - 설치 결과: $PREFIX/agy-gjc-mgr, $PREFIX/agm (심링크)
#
set -euo pipefail

case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*) export MSYS=winsymlinks:nativestrict ;; esac

IS_WIN=0
case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) IS_WIN=1 ;; esac

HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
SRC="$HERE/bin/agy-gjc-mgr"
PREFIX="${PREFIX:-$HOME/.local/bin}"
BIN="$PREFIX/agy-gjc-mgr"
ALIAS="$PREFIX/agm"

say()  { printf '\033[36m%s\033[0m\n' "$*"; }
ok()   { printf '\033[32m%s\033[0m\n' "$*"; }
warn() { printf '\033[33m%s\033[0m\n' "$*" >&2; }
err()  { printf '\033[31m%s\033[0m\n' "$*" >&2; }

if [[ ! -f "$SRC" ]]; then
  err "실행 파일을 찾을 수 없습니다: $SRC"
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  err "python3 (3.10+) 가 PATH 에 없습니다."
  exit 1
fi

chmod 755 "$SRC"
mkdir -p "$PREFIX"

say "설치: $SRC → $BIN (단축: $ALIAS)"
ln -sf "$SRC" "$BIN"
ln -sf "$SRC" "$ALIAS"

if [[ "$IS_WIN" -eq 1 && -n "${LOCALAPPDATA:-}" ]]; then
  WINGET_LINKS="$(cygpath -u "$LOCALAPPDATA")/Microsoft/WinGet/Links"
  if [[ -d "$WINGET_LINKS" ]]; then
    cat > "$WINGET_LINKS/agy-gjc-mgr.cmd" <<CMD
@echo off
python3 "$SRC" %*
CMD
    cat > "$WINGET_LINKS/agm.cmd" <<CMD
@echo off
python3 "$SRC" %*
CMD
    ok "WinGet Links 래퍼 생성됨: agy-gjc-mgr.cmd, agm.cmd"
  fi
fi

ok "설치 완료: $BIN, $ALIAS"

command -v agy >/dev/null 2>&1 || warn "주의: 'agy' CLI 가 PATH 에 없습니다."
command -v gjc >/dev/null 2>&1 || warn "주의: 'gjc' CLI 가 PATH 에 없습니다."

case ":$PATH:" in
  *":$PREFIX:"*) ;;
  *) warn "참고: '$PREFIX' 가 현재 PATH 에 없습니다. 셸 설정에 export PATH=\"$PREFIX:\$PATH\" 를 추가하세요." ;;
esac

cat <<'NEXT'

빠른 시작:
  agy-gjc-mgr doctor                    # agy / gjc / ACP / OAuth / 스킬 환경 진단
  agy-gjc-mgr                           # 인터랙티브 TUI 대시보드 실행 (단축: agm)
  agy-gjc-mgr gjc                       # GJC 하네스 + agy 모델 (bridge 모드) 실행
  agy-gjc-mgr gjc-profile presets       # GJC용 agy 역할 프리셋 목록 확인
NEXT
