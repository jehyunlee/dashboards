# Setup

이 문서는 새 Mac mini 또는 새 클라이언트 Mac에서 Jehyun Dashboards를 사용할 때 필요한 설정을 정리합니다.

## 전제 조건

### 공통

- GitHub 계정과 `jehyunlee/dashboards` 접근 권한
- SSH key 기반 GitHub push/pull 설정
- Python 3

### Mac mini, 서버/작성 머신

- 저장소 쓰기 권한
- `main` 브랜치 체크아웃: 정적 사이트와 도구 코드
- `data` 브랜치 체크아웃: 공개 JSON 데이터 게시용
- OpenAI, Anthropic, Google API key
- OpenAI/Anthropic 사용량까지 보려면 provider admin key
- 선택: [Gajae Code](https://github.com/Yeachan-Heo/gajae-code)(`gjc`)/Codex/Claude Code/Gemini CLI 사용량을 받는 로컬 usage receiver

### macOS 위젯을 설치할 클라이언트

- macOS 14 이상 권장
- `/usr/bin/swiftc` 사용 가능해야 함. 보통 Xcode Command Line Tools 또는 Xcode 설치로 해결됩니다.
- `/Applications`에 앱을 설치할 수 있는 권한

## 저장소 배치

권장 배치입니다.

```bash
# Mac mini: 소스 작성/커밋/push
git clone git@github.com:jehyunlee/dashboards.git ~/pc_agent/dashboards

# Mac mini: data 브랜치 게시용 별도 worktree/clone
git clone -b data git@github.com:jehyunlee/dashboards.git ~/pc_agent/dashboards-data
```

`tools/token_status.py`의 기본 데이터 저장소 위치는 `~/pc_agent/dashboards-data`입니다. 다른 위치를 쓰면 `DASHBOARD_REPO`로 넘깁니다.

```bash
DASHBOARD_REPO=/path/to/data-branch-checkout python3 tools/token_status.py
```

## 키 설정

`tools/token_status.py`는 다음 순서로 키를 읽습니다.

1. `PC_KEYS_ENV` 또는 기본 `~/pc_agent/keys.env`
2. `PC_LOCAL_KEYS` 또는 기본 `~/Documents/paper-curation/docs/_local_keys.json`
3. `PC_DASHBOARD_KEYS` 또는 기본 `~/pc_agent/dashboard_keys.json`
4. 현재 프로세스 환경변수

### `keys.env` 예시

```bash
OPENAI_API_KEY=sk-...
OPENAI_ADMIN_KEY=sk-admin-...
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_ADMIN_KEY=sk-ant-admin-...
GOOGLE_API_KEY=AIza...
```

`ANTHROPIC_API_KEY`와 `OPENAI_API_KEY`를 `.zshenv`/`.zshrc`에서 전역 export하지 마세요. Claude Code와 Codex는 환경변수의 API key를 OAuth 구독 인증보다 우선하므로, CLI 사용량이 종량제 API로 과금되고 구독 telemetry와 중복 표시됩니다. API 작업에는 `keys.env`를 해당 프로세스에서만 명시적으로 읽히고, CLI 인증은 `claude auth status` 등으로 `subscriptionType`이 표시되는지 확인합니다.

지원하는 별칭:

- OpenAI: `OPENAI_API_KEY`, `openai_key`
- OpenAI Admin: `OPENAI_ADMIN_API_KEY`, `OPENAI_ADMIN_KEY`
- Anthropic: `ANTHROPIC_API_KEY`, `anthropic_key`
- Anthropic Admin: `ANTHROPIC_ADMIN_API_KEY`, `ANTHROPIC_ADMIN_KEY`
- Google/Gemini: `GOOGLE_API_KEY`, `GEMINI_API_KEY`, `google_api_key`, `gemini_api_key`

API 접속 상태 probe는 모델 quota를 소모하므로 실행하지 않습니다. Admin key가 없으면 월간 사용량/비용 또는 5분 단위 API 사용량 일부가 비어 있을 수 있습니다.

## 데이터 게시

토큰 상태를 한 번 게시하려면 Mac mini에서 실행합니다.

```bash
DASHBOARD_REPO=$HOME/pc_agent/dashboards-data \
python3 $HOME/pc_agent/dashboards/tools/token_status.py
```

게시 결과:

- `data/tokens.json`: 현재 provider별 상태
- `data/tokens_history.json`: 5분 단위 토큰 사용량 표본 이력

스크립트는 `data` 브랜치에서 pull/rebase 후 변경된 JSON을 commit/push합니다.

## 5분 단위 실행

이 저장소는 특정 launchd plist를 강제하지 않습니다. Mac mini 운영 환경에 맞게 launchd, cron, 또는 다른 scheduler로 5분마다 실행하면 됩니다.

launchd/cron에서 실행할 명령의 핵심은 같습니다.

```bash
DASHBOARD_REPO=$HOME/pc_agent/dashboards-data \
PC_KEYS_ENV=$HOME/pc_agent/keys.env \
python3 $HOME/pc_agent/dashboards/tools/token_status.py
```

## 구독 토큰 사용량 수집

`tools/token_status.py`는 구독/CLI 사용량을 다음 로컬 파일에서 읽습니다.

- `PC_OTEL_USAGE` 또는 `~/pc_agent/otel/usage_local.json`
- `PC_OTEL_USAGE_API` 또는 `~/pc_agent/otel/usage_api_local.json`

[Gajae Code](https://github.com/Yeachan-Heo/gajae-code)(`gjc`) 세션 사용량은 `tools/gjc_usage_reporter.py`가 로컬 receiver로 전송합니다.

```bash
PC_GJC_USAGE_ENDPOINT=http://localhost:4318/gjc/usage \
python3 tools/gjc_usage_reporter.py
```

맥북의 `gjc_usage_reporter.py`는 `codex_usage.py`, `native_usage.py`와 같은 폴더에 설치합니다. 이 수집기는 GJC 외에도 다음 기록의 최근 30일 사용량을 읽고 최근 24시간을 5분 단위로 표시합니다.

- Codex: `$CODEX_HOME`(기본 `~/.codex`)의 `sessions` 및 `archived_sessions`에서 누적값의 증가분만 집계합니다. `.jsonl.zst` 보관본은 `zstd`(Homebrew `brew install zstd`)로 메모리에서 읽으며 같은 이름의 원본과 중복 집계하지 않습니다. `orca_desktop` 등 명시적인 앱 출처만 앱 소계에 포함합니다.
- Claude Code: `$CLAUDE_CONFIG_DIR`(기본 `~/.claude`)의 `projects`, Claude 앱 `local-agent-mode-sessions`의 Cowork 기록에서 응답별 사용량을 한 번만 집계합니다. 로컬 모델은 제외합니다. 앱 소계는 데스크톱 출처가 확인된 Code·Cowork이며, 일반 Claude 채팅과 Gemini 앱의 토큰 수는 확인할 수 없어 포함하지 않습니다. 메시지 수·크기나 구독 잔여량은 토큰으로 환산하지 않습니다.
- Antigravity CLI: `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl`에서 완료된 Gemini 응답을 집계. 복사본·분할 기록은 중복 합산하지 않음
- Gemini CLI: `~/.gemini/tmp/**/chats/session-*.jsonl`에서 사용량을 집계
- Gemini Mac 앱은 로컬 `ChatInfo2.store`에서 최근 24시간 사용자 메시지가 있는지만 확인합니다. 기록이 있으면 일부 누락으로 표시합니다. 대화 본문·식별자·메시지 크기나 건수는 가져오지 않고, 캐시에 기록이 없어도 사용량이 0이라고 단정하지 않습니다.
- Paper Curation KG: `~/Library/Logs/paper-curation/kg-usage.sqlite3`(사용자 전용)에서 비저장 Claude Code·Codex의 5분 합계를 읽어 구독에 포함합니다. KG 집계 시작 전 구간이 남은 첫 24시간은 일부 누락입니다. 추가 크레딧은 별도 표기하며 Antigravity는 원래 기록에서만 셉니다.
- KG의 유료 API 전환분은 구독과 분리합니다. Anthropic API는 조직 통계와 같은 5분 구간의 큰 값을 사용하며, 조직 청구액을 변경하지 않습니다. 요청·완료 시각이 다른 집계 사이에는 오차가 생길 수 있습니다. Gemini API는 GJC와 합산하며 KG의 실제 비용을 모르면 합계 비용을 표시하지 않습니다.

독립 CLI 기록은 맥미니로 보내는 GJC 전송 큐와 분리합니다. 맥북은 `data` 작업 트리가 설정된 경우 집계값을 직접 게시합니다. 대화 본문·파일 경로·응답 식별자는 게시하지 않습니다. 구독 그래프의 마지막 사용 구간은 5분 구간의 시작 시각으로, 데이터 갱신 시각과 다릅니다. 원본 미연결·일부 누락·갱신 지연 상태라면 0으로 표시되더라도 실제 사용량이 없다고 볼 수 없습니다.

실제 receiver와 LaunchAgent 구성은 개인 운영 환경에 속합니다. 핵심은 5분 bin 단위 JSON이 위 경로에 생성되어야 토큰 대시보드가 subscription/API 사용량 그래프를 채울 수 있다는 점입니다.

## 클라이언트 Mac 위젯 설치

클라이언트 Mac은 소스를 직접 수정하지 않고 Mac mini가 push한 결과만 받아 설치합니다.

```bash
git clone git@github.com:jehyunlee/dashboards.git
cd dashboards
./tools/install_from_macmini.sh
```

이 스크립트는 다음을 수행합니다.

1. `origin/main` fast-forward pull
2. local commit hook 설정
3. WidgetKit 앱 빌드
4. `/Applications/Jehyun Dashboard Widgets.app` 설치
5. `chronod` 재시작 후 앱 열기

## GitHub Pages 배포

`.github/workflows/pages.yml`은 `main` 브랜치 push 때 실행됩니다. 빌드 시:

- `main` 브랜치의 정적 HTML/CSS/JS
- `data` 브랜치의 `data/*.json`

을 합쳐 GitHub Pages artifact로 배포합니다.
