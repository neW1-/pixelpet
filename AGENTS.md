# PixelPet Agent Notes

## Working in this checkout

- Start in the repository root with Python 3.11+ and the editable install in `.venv`. See [Quick Start](README.md#quick-start).
- Check `git status -sb` and `git diff -- config.toml` before switching branches or staging. The display selector writes manual choices into this tracked file. Preserve local changes and stage settings only when intended.
- Use `.venv/bin/pixelpet run --dry-run --once --theme classic --mode rate_limits` for a single render without Bluetooth. A stream tick emits one PNG. Use `--playback gif` to inspect the full animation.
- Read [pixelhelp.txt](pixelhelp.txt) for the local shortcuts. The sourceable Zsh functions live in `scripts/pixelpet.zsh`. The user's checkout paths and macOS login plist live outside this repository.
- The 64×16 B.K. Light panel is configured as `wide` (BLE name `LED_BLE_C8671CDF`). See [addresses.txt](addresses.txt) for the last discovered UUID. Run `pixelpet scan` again if it stops connecting.

## High-value commands
- Run from source with imports working: `PYTHONPATH=src python -m pixelpet.cli <subcommand>`.
- Tests use `unittest` discovery (not `pytest`): `PYTHONPATH=src python -m unittest discover -s tests`.
- Focused test runs: `PYTHONPATH=src python -m unittest tests.test_opencode_state` or `... tests.test_opencode_state.OpencodeStateReaderTest.test_running_tool_sets_working_activity`.

## Architecture that affects edits
- Single package: `src/pixelpet`; console entrypoint is `pixelpet.cli:main` in `pyproject.toml`.
- Runtime flow: `src/pixelpet/cli.py` -> `src/pixelpet/daemon.py` -> backend reader (`codex_state.py` / `opencode_state.py` / `vscode_state.py` / `claude_state.py`) -> display driver.
- Multiple backends compose via `CompositeStatusReader` in `daemon.py`; `StatusSnapshot` carries `backend`, `cost`, and `usage` fields threaded through marquee rendering.
- Pet packs are runtime data, not docs: `assets/pets/<pet_id>/pet.json` must map every required status to real GIF files.

## Display modes and themes

- `config.py` defines `THEMES` in cycling order and `LIVE_THEMES` for animated Codex displays. `scripts/select_display.sh` uses that order for `next`. Update [pixelhelp.txt](pixelhelp.txt) and [README.md](README.md) with new choices.
- The ten dedicated 64×16 animations are registered in `wide_themes.WIDE_THEMES`: radar, bot, peaks, lighthouse, jelly, rocket, cat, terminal, reactor and signal. The local `pixelwide` Zsh function selects them, with `pixelwide next` cycling through the ten in order. The standard selector (`scripts/select_display.sh wide <theme>`) accepts all 19 themes.
- In `pet` mode, `state_reader_for_config` uses the selected assistant backends. Composite selection groups approval and input first, then sorts by update time and status priority.
- In `rate_limits` mode, `[limits] backend` selects Codex, OpenCode Go (`opencode_cli`), Claude or Hermes. Static themes read the matching limits module (`codex_rate_limits.py`, `opencode_rate_limits.py`, `claude_rate_limits.py` or `hermes_rate_limits.py`) directly. Animated themes read the same assistant's state plus a separate quota snapshot. `pixelpet status` defaults to pet mode. With explicit rate-limit mode it prints the selected reader's result.
- `CodexRateLimitReader` scans active and archived rollouts for account token-count events. Codex displays remaining percentages and Claude displays used ones: render `RateLimits.short_shown` / `weekly_shown`, and use `*_remaining` only for warning colors. Keep expired and missing windows distinct from zero remaining. Reset countdowns change independently of new log writes.
- `rate_limit_display.py` owns static layouts and HAL idle. HAL activity uses the pet marquee. `live_themes.ART` registers compact animations and `detail_themes.PANELS` registers scrolling ones. `wide_themes.py` lays both out on 64×16 panels, so new artwork also needs an entry there. Keep idle and active paths consistent across all six statuses.
- Include visible values in render keys and bump the relevant renderer version when artwork changes. Check fit at 0%, 100% and unavailable values on 32×32. Relevant suites include `test_rate_limits.py`, `test_schedule.py` and `test_hot_reload.py`.

## Backend/config traps
- CLI `--assistant-backend` only accepts `codex_desktop`, `opencode_cli`, `vscode_copilot`, or `claude_code`.
- Config parser accepts aliases (`opencode` / `codex` / `vscode` / `claude`) and normalizes them; CLI does not.
- Default config path is repo-root `config.toml`; missing file falls back to `RuntimeConfig` defaults.
- TOML strings must be quoted (`backend = "opencode_cli"`); unquoted values fail parsing.
- `vscode_copilot` reads three VS Code session sources: `*/GitHub.copilot-chat/transcripts/*.jsonl`, `*/chatSessions/*.jsonl`, and `globalStorage/emptyWindowChatSessions/*.jsonl`; each is parsed differently (`read_jsonl_tail` events vs. `{"kind":N,"k":[...],"v":...}` mutation ops via `read_copilot_session_state`).
- Codex token usage comes from the `threads.tokens_used` column; codex dollar cost is extracted from rollout events (may be `None`).
- `vscode_copilot` token usage sums `promptTokens` + `completionTokens` per request from the `chatSessions` / `emptyWindowChatSessions` mutation logs via `session_tokens`; legacy transcripts and `session-store.db` carry no usage. Requires correct `_set_path` replay (int keys into `requests` list).

- `claude_code` depends on undocumented Claude Code files: `sessions/<pid>.json` (`status` is `busy`, `idle` or `waiting`, with `waitingFor`), `projects/*/<sessionId>.jsonl`, and `cachedUsageUtilization` in `.claude.json`. Assistant events repeat their usage, so tokens are counted once per message ID.

## Playback/hot-reload quirks
- `cli.run_with_hot_reload` watches the config stamp and rechecks automatic profiles on minute changes. `scheduled_display` chooses the most recent local start, wrapping across midnight. CLI overrides are reapplied after reload. Restart the running daemon for Python edits.
- `daemon.py` distinguishes static screens from animation playback. Static screens send only changed renders. A device switch connects the new panel before blanking the old panel.
- `pixelpet run` hot-reloads config by default; disable with `--no-hot-reload` or `[daemon].hot_reload = false`.
- `playback` modes are `gif` and `stream`; code default is `gif`.
- `stream` mode extracts/caches PNG frames under `.pixelpet/render-cache/frames` and requires Pillow.
- `replay_gifs` only impacts GIF playback: unchanged GIFs can be resent after their own duration.

## Scripts and assets
- Startup scripts use the editable install in `.venv`. See [Quick Start](README.md#quick-start) to rebuild it after a Python upgrade.
- `scripts/start_pixelpet.sh` uses `.pixelpet/pixelpet.pid` and `.pixelpet/pixelpet.log`. Check for an existing `com.pixelpet.chatgpt` job before starting another process. `scripts/stop_pixelpet.sh` handles both launch methods.
- On the local Mac, a separate wide-panel session may be running under `com.pixelpet.wide`. Check both launch jobs before connecting to the wide panel. The Zsh functions use `PIXELPET_SQUARE_ROOT` and `PIXELPET_WIDE_ROOT` to route selections, status, and stop commands to the correct checkout. Distinct roots allow simultaneous sessions.
- `display_status.py` publishes `.pixelpet/display.status` after a successful tick. It checks the recorded PID when reporting settings. This is a snapshot, not an independent Bluetooth probe.
- Built-in asset generation rewrites `assets/pets/dino/gifs` and `assets/pets/hal/gifs` via `scripts/generate_builtin_dino.py` and `scripts/generate_builtin_hal.py`.
