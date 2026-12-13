# agy-gjc-mgr

[English](README.md) | **한국어**

**Google Antigravity CLI (`agy`)** 와 **Gajae-Code (`gjc`)** 하네스를 **정지(ToS 위반) 위험 없이** 함께 관리·실행하는 개인용 통합 CLI 및 인터랙티브 TUI 대시보드입니다.

> **비공식 서드파티 도구입니다.** Google 및 Gajae-Code 와 제휴·승인 관계가 없습니다.
> 문서화된 공식 CLI·환경변수만 사용하며, OAuth 토큰 추출·프록시·계정 풀링을 절대 수행하지 않습니다. [`NOTICE.md`](NOTICE.md) 참고.

---

## 한눈에 보기 (30초 요약)

- **무엇을 하는 도구인가요?**
  - **GJC (`gjc`)** = 코딩 도구(파일 읽기/수정, 터미널, 계획·리뷰 워크플로)와 하네스
  - **Antigravity (`agy`)** = AI 모델(Gemini 4 Neon/Carbon/Hydrogen, Claude Opus/Sonnet 5.5)
  - **`agy-gjc-mgr` (단축 `agm`)** = 이 둘을 **계정 정지 걱정 없이** 연결·관리하고, 남은 쿼터와 계정 상태를 한 화면(TUI)에서 보며 바로 실행하는 리모컨입니다.
- **왜 밴(정지) 위험이 없나요?**
  - 로그인 토큰을 몰래 뽑아 `/v1` 프록시로 돌리거나 여러 계정을 자동 로테이션하지 않습니다.
  - Google이 공식 제공하는 `agy` CLI 명령(`agy acp`, `agy login --status`, `agy logout`, `agy usage`)과 공식 API 키/ADC 환경변수만 사용합니다.

## 초간단 3단계 시작

```bash
# 1) 설치 (Python 3.10+만 있으면 됨, 별도 패키지 설치 없음)
git clone https://github.com/yazzang-homelab/agy-gjc-mgr.git
cd agy-gjc-mgr
./install.sh

# 2) 현재 로그인된 agy 계정을 내 슬롯으로 등록 (최초 1회)
agm add personal --mode oauth
agm mark-oauth personal
agm default personal

# 3) 대시보드 열기 또는 바로 GJC + agy 모델 실행!
agm                  # 대시보드 (쿼터·모델·상태 한눈에 보기 → g 누르면 GJC 실행)
agm gjc              # 바로 GJC 도구/하네스 + agy 모델 실행
```

---

[`yazzang-homelab/agy-acct`](https://github.com/yazzang-homelab/agy-acct) 의 엄격한 Anti-Ban 철학을 계승하면서, `agy v1.5.30+` 공식 인증 CLI(`agy login --status`, `agy logout`, `--no-browser`), `gjc` 공식 ACP 프로바이더(`agy acp` `bridge`/`agent` 모드), 그리고 실시간 쿼터·역할 모델·헬스 대시보드 TUI를 통합했습니다.

---

## 핵심 Anti-Ban 원칙

1. **OS Keyring 추출·스왑 금지**: `gemini:antigravity` 비밀값을 절대 읽거나 복사·교체하지 않습니다.
2. **내부 상태 변조 금지**: `installation_id`, `jetski_state.pbtxt`, `conversation_summaries.db` 를 수정하지 않습니다.
3. **429 자동 로테이션 · 다계정 풀링 · OAuth `/v1` 프록시 금지**: 공식 런타임(`agy` / `agy acp`)과 공식 API 키/ADC 경로만 사용합니다.
4. **4중 OAuth 안전 가드**:
   - 실행 중인 `agy` / `agy acp` / `antigravity` 프로세스 감지 시 전환 차단
   - 전 플랫폼 공식 `agy login --status` 로 로그아웃 여부 확인 (Linux/macOS/Windows 모두 지원)
   - 단시간 반복 전환 쿨다운(`AGY_OAUTH_COOLDOWN_SEC=3600`)
   - 슬롯 `ACCOUNT_EMAIL` 메타데이터와 실제 로그인 계정 불일치 시 실행 차단
5. **`~/.agy-accounts` 완전 호환**: 기존 `agy-acct` 슬롯 디렉터리와 `slot.conf` 포맷을 그대로 인식합니다.

---

## 설치

외부 Python 패키지 의존성이 없습니다(Python 3.10+ 표준 라이브러리만 사용).

```bash
git clone https://github.com/yazzang-homelab/agy-gjc-mgr.git
cd agy-gjc-mgr
./install.sh
```

기본적으로 `~/.local/bin/agy-gjc-mgr` 와 단축 명령 `~/.local/bin/agm` 이 설치됩니다.

---

## 주요 사용법

### 1. 인터랙티브 TUI 대시보드

```bash
agy-gjc-mgr                  # 또는 agm (TTY 환경에서 TUI 실행)
agy-gjc-mgr tui --snapshot   # 비대화형 텍스트 스냅샷 출력
```

**TUI 단축키**
- `1` / `2` / `3` / `Tab`: 탭 전환 (`Slots & Quota` / `GJC Harness & Models` / `Health & Skills`)
- `↑` `↓` / `j` `k`: 슬롯 선택
- `g`: 선택한 슬롯으로 **GJC (`gjc`)** 실행 (`bridge` 또는 `agent` 모드)
- `a` / `Enter`: 선택한 슬롯으로 **`agy` CLI** 실행
- `m` / `p`: `GJC_AGY_MODE` (`bridge` ↔ `agent`) / `GJC_AGY_PERMISSION_MODE` (`allow` ↔ `deny`) 토글
- `s`: OAuth 안전 전환 가드 실행 (조건 미충족 시 자동 차단 및 사유 표시)
- `d`: 기본 슬롯 설정 | `u`: 라이브 쿼터 새로고침 | `r`: 전체 새로고침 | `q` / `Esc`: 종료

### 2. GJC 도구·하네스 + `agy` 모델 실행

```bash
# 기본 bridge 모드 (GJC 도구/권한/훅/워크플로 + agy 모델)
agm gjc personal
agm gjc personal --model agy/gemini-4-neon:high -- -p "코드 구조 요약해줘"

# 보수적 네이티브 에이전트 모드 (GJC_AGY_MODE=agent)
agm gjc personal --agy-mode agent

# 라이브 agy 모델 목록 확인 (gjc models agy)
agm gjc-models
```

### 3. GJC 역할 프로필 프리셋 관리 (`models.yml` 안전 반영)

`config.yml` 의 `modelProfile.ownership` 을 절대 직접 건드리지 않고 `~/.gjc/agent/models.yml` 의 `profiles:` 섹션만 백업 후 안전하게 추가합니다.

```bash
agm gjc-profile presets                 # 추천 프리셋 목록 (agy-balanced, agy-gemini-only 등)
agm gjc-profile preview agy-balanced    # YAML 및 /model 명령 미리보기
agm gjc-profile apply agy-gemini-only   # 백업 후 models.yml 에 안전 반영
# 이후 공식 명령으로 활성화:
gjc --mpreset agy-gemini-only
```

### 4. 슬롯 · 인증 · 스킬 · 진단

```bash
agm doctor                              # agy/gjc/ACP/OAuth 정합성/시크릿 위생 종합 진단
agm add personal --mode oauth           # 개인 OAuth 슬롯 등록
agm mark-oauth personal                 # 현재 로그인된 agy 계정과 이메일 자동 동기화
agm add work-api --mode api --key-file  # Gemini API Key 슬롯 (즉시 전환)
agm add corp --mode adc --project my-p  # GCP ADC 슬롯 (즉시 전환)
agm login personal --no-browser         # 헤드리스/SSH 공식 로그인
agm logout                              # 프로세스 확인 후 공식 agy logout
agm switch personal2                    # 3중 Anti-Ban 가드 OAuth 전환
agm usage                               # 공식 agy usage --json 프로그레스 바 출력
agm skills status                       # ~/.agents, ~/.claude, ~/.gjc 스킬 현황
agm skills link-gjc --from agents       # ~/.agents/skills -> ~/.gjc/agent/skills 안전 연결
```

---

## 테스트

```bash
python3 -m unittest discover -s tests -v
```
