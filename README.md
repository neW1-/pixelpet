# PixelPet

PixelPet displays assistant activity or Codex and Claude quota information on 32×32 and 64×16 iPixel/MT Bluetooth LED panels. The checked-in [configuration](config.toml) selects rate limits. With no configuration file, the default is pet mode.

## Quick Start

Run these commands from the repository root with Python 3.11 or newer. The Dino and HAL GIFs are included.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
source .venv/bin/activate
pixelpet pets validate hal
pixelpet status
pixelpet run --mode rate_limits --theme classic --dry-run --once
```

For a new machine, run `pixelpet scan` and update `[display.devices]` with the addresses reported locally. Review the backend paths in `config.toml`. Remove machine-specific path overrides to use your own home directory defaults.

Choose one foreground command. Press Ctrl-C to stop it. If a background job already controls the display, stop it first.

```bash
pixelpet run --device 1 --mode pet --pet dino
pixelpet run --device 2 --mode rate_limits --theme terminal
```

Use `pixelpet show needs_input --pet hal --dry-run --playback gif` to render a specific pet state. With stream playback, `run --once` sends one frame.

## Background operation

Start or stop the background daemon with the project script:

```bash
scripts/start_pixelpet.sh
scripts/stop_pixelpet.sh
```

`start_pixelpet.sh` writes logs and the PID under `.pixelpet/`. If the daemon
exits during startup, the script removes the stale PID file and prints the log
output from that failed launch.

On macOS, `start_pixelpet.command` also prepares the Python app's Bluetooth
permission metadata. It uses the project's `.venv`, which should be created
with a framework build of Python.

If a Python upgrade removes the interpreter used by `.venv`, rebuild it from
the project directory with an installed Python 3.11 or newer:

```bash
python3 -m venv --clear .venv
.venv/bin/python -m pip install -e .
```

The daemon hot-reloads `config.toml` by default while `pixelpet run` is active.
Use `hot_reload = false` under `[daemon]` or pass `--no-hot-reload` to disable it.

If the Bluetooth link drops or the panel is off, the daemon keeps retrying, at
most 30 seconds apart, and resumes when the panel is back.

### Start at login

On macOS, install PixelPet as a login item:

```bash
bash scripts/login_item.sh install
bash scripts/login_item.sh uninstall
```

Allow Bluetooth for PixelPet when macOS asks. The permission belongs to a small
launcher app built under `.pixelpet/`, which needs Apple's Command Line Tools.
The start and stop scripts keep working. After a stop, PixelPet starts again at
the next login.

### Select a display and display mode

Choose a saved Bluetooth device and the screen content in `config.toml`:

```toml
[display]
device = "2"
mode = "rate_limits" # pet | rate_limits

[display.devices]
"1" = "D30AD339-264E-F3D0-E238-DE968A9DB065" # LED_BLE_1F164BC0
"2" = "302B68A4-AED5-18B0-39D6-0C817C63D82C" # LED_BLE_F16C3591
```

Change `device` from `"2"` to `"1"` to move the running daemon to the other
display. The original `address` setting also works for configs without a
selected device. To temporarily select a device or mode at startup:

```bash
pixelpet run --device 1 --mode rate_limits
pixelpet run --device 2 --mode pet
```

With the checked-in settings, `pixelpet run` looks for the B.K. Light LED Fun
Screen first and falls back to display `2`. This uses `device = "auto"` and
the `preferred_device` and `fallback_device` entries under `[display]`.
Pass `--device` or `--address` to choose a specific panel. Day and night
profiles can also select a specific panel.

PixelPet reads the panel dimensions at connection. On the 64×16 display,
`pixelpet run --mode pet` uses the wide pet layout.
`pixelpet run --mode rate_limits --theme bars` shows side-by-side quota
panels. Animated quota themes place their artwork on the left, with the
activity or status above both percentages on the right. The `hal` theme uses
the selected pet with the assistant status and both percentages.

### macOS shortcuts and scheduling

The [shortcut guide](pixelhelp.txt) lists all 20 themes in cycle order. The aliases are local shell settings. To install them, set `PIXELPET_ROOT` to your checkout in `~/.zshrc` and add the following lines, then open a new shell.

```bash
PIXELPET_ROOT="$HOME/Documents/ChatGPT/Pixelpet"
alias pixel1='bash "$PIXELPET_ROOT/scripts/select_display.sh" 1'
alias pixel2='bash "$PIXELPET_ROOT/scripts/select_display.sh" 2'
alias pixelauto='bash "$PIXELPET_ROOT/scripts/select_display.sh" auto'
alias pixelstop='bash "$PIXELPET_ROOT/scripts/stop_pixelpet.sh"'
alias pixelstatus='"$PIXELPET_ROOT/.venv/bin/python" -m pixelpet.display_status'
alias pixelhelp='cat "$PIXELPET_ROOT/pixelhelp.txt"'
```

Use `pixel1 radar` or `pixel2 next` to choose a display and enter manual mode. Both commands update the tracked `config.toml` and start a daemon if needed. Omitting the theme reuses the saved manual theme. `pixelstatus` reports the last settings published by the running daemon.

`pixelauto` resumes the local schedule. The supplied profiles select LED 1 with bars at 35% from 07:00 and LED 2 with minimal at 8% from 22:00. Edit `[schedule.day]` and `[schedule.night]` to change the start times, devices, themes or brightness. Enable hot reload for transitions. A successful handoff blanks the previous display.

The selector reuses the existing job or PID, loads an installed `~/Library/LaunchAgents/com.pixelpet.chatgpt.plist`, or submits a session job logging to `/private/tmp/pixelpet-chatgpt.log`. Login startup requires `scripts/login_item.sh install`. Its log paths are in the plist. `pixelstop` stops updates. The panel may retain its last frame.

## Codex rate limits

Static themes show remaining quota and reset times for the short window above the week. Choose `classic`, `dusk`, `minimal`, `bars`, `jumbo`, `ember`, `battery` or `orbit`.

The animated themes follow Codex Desktop. HAL shows remaining percentages
beside its eye, with H for the short window and W for the week. In `bot`,
`radar`, `peaks`, `lighthouse`, `jelly`, `rocket` and `cat`, activity appears above the animation and remaining
percentages below (short window first). Idle frames label both limits.

The `terminal`, `reactor` and `signal` themes use HAL's badge and quota column.
The top line scrolls the current status, working activity and thread title.
The artwork changes for idle and active turns. A question mark signals an
approval, an exclamation mark requests input, X indicates failure and OK
marks completion.

PixelPet reads the latest account limits from local Codex rollout logs. The short window follows the reported duration, often five hours. A timer such as `6D03:05` means six days, three hours and five minutes. After a reset, the timer shows `NOW` and the percentage is unavailable until a fresh report arrives. Dashes indicate missing data.

`pixelpet status` prints assistant activity. With `status --mode rate_limits`, static themes print percentages and timers while animated themes report Codex activity. To inspect quotas regardless of the selected theme, use this command from the activated environment.

```bash
python -c 'from pixelpet.config import load_config; from pixelpet.codex_rate_limits import CodexRateLimitReader; print(CodexRateLimitReader(load_config().codex_home).current_status().reason)'
```

## Claude rate limits

Every theme can follow Claude Code instead of Codex. Static themes show the
5-hour and weekly plan limits, and animated themes also follow Claude's status,
activity and session title. Percentages and gauges show quota used, matching
Claude Code's `/usage`. Codex themes show quota left.

```toml
[limits]
backend = "claude_code" # codex_desktop | claude_code

[claude]
home = "~/.claude"
```

Use `--limits-backend claude_code` for a temporary override. PixelPet reads the
usage that Claude Code caches in `~/.claude.json` and makes no network requests.
The percentages are only as recent as Claude Code's last refresh. After a window
resets, its percentage shows dashes until Claude Code fetches new usage.

## Stocks

Stocks mode rotates through live quotes. Each page shows the ticker, price,
change since the previous close and the day's chart with a dashed
previous-close line. Symbols use Yahoo Finance's format, such as `ASML.AS`.

```toml
[display]
mode = "stocks"

[stocks]
symbols = ["NVDA", "ASML.AS"] # up to 20
seconds_per_stock = 5
refresh_seconds = 30
slide = true # scroll name, price and change on one line instead of switching pages
slide_step_px = 2 # sliding speed
```

`scripts/select_display.sh wide stocks` switches to stocks, and naming a theme
switches back to rate limits. Quotes come from an unofficial Yahoo Finance
endpoint, which receives your symbols. Some exchanges are delayed. During an
outage the last quotes stay up and turn grey after ten minutes.

## Playback and pet marquee

Static themes send a new image when the visible values change. The supplied configuration streams PNG frames for animations. GIF playback sends the entire animation in one transfer.

For GIF playback, `replay_gifs = true` resends an unchanged animation after its duration. Tune `scroll_step_px` and `max_frames` to limit marquee size. Choose a single source (`thread_title`, `reason`, `activity`, `status` or `thread_id`) or combine them as follows.

```toml
[marquee]
source = "rotate"
sources = ["status", "activity", "thread_title"]
separator = " / "
per_source_max_chars = 16
scroll_step_px = 2
max_frames = 72
badge_patterns = true
```

`max_chars` still controls a single-source marquee. When `source = "rotate"`,
`per_source_max_chars` caps each configured source before they are joined with
`separator`.

With `badge_patterns = true`, PixelPet redraws the upper-left badge at runtime:
orange blinks for approval, blue pulses for input, red flashes for failed/offline,
green on done. While working, the badge color follows the active agent:
blue for `vscode_copilot`, red for `codex_desktop`, orange for `opencode_cli`, terracotta for `claude_code`.

### Cost / token overlay

In pet mode, the column below the badge shows session usage for the active agent under `show_cost = true`:

- `opencode_cli` shows a dollar `cost` (e.g. `0.42` → `0` / `42`).
- `codex_desktop` shows raw token count from the Codex `threads.tokens_used`
  column (e.g. `37,394` → `37` / `K`).
- `vscode_copilot` shows the total prompt + completion tokens summed from the
  session request records (`chatSessions` / `emptyWindowChatSessions`), e.g.
  `21,179` → `21` / `K`.

- `claude_code` shows the session's input, cache-write and output tokens. Cache
  reads and subagent transcripts are excluded.

Overlay values are folded into the rendered GIF cache key, so a new cost or token
count re-renders instead of replaying a stale GIF.

## Assistant Backends

Pet mode accepts these backends.

- `codex_desktop` reads local thread metadata, rollout events and approval logs.
- `opencode_cli`: reads the local OpenCode SQLite database directly, across all unarchived OpenCode sessions.
- `vscode_copilot`: reads VS Code Copilot agent-mode session state. VS Code
  stores live sessions in `workspaceStorage/<hash>/chatSessions/*.jsonl`
  (mutation logs) and `globalStorage/emptyWindowChatSessions/*.jsonl`
  (snapshots); legacy sessions live in
  `workspaceStorage/<hash>/GitHub.copilot-chat/transcripts/*.jsonl`. All three
  are read under the VS Code user data directory, enriched with session metadata
  from `globalStorage/github.copilot-chat/session-store.db`.
  Newer agent-host sessions are resolved through `globalStorage/agent-host.db`
  to `~/.copilot/session-state/<sdkSessionId>/events.jsonl`. Only sessions
  registered with VS Code are included.

- `claude_code`: reads running Claude Code sessions (terminal and IDE) from
  `~/.claude/sessions/*.json` and their transcripts under `~/.claude/projects`.
  Requires a Claude Code version that records a `status` in those session files.

Set `backend` to one quoted name or a list. When watching several backends, pending approval and input requests take precedence. Within each group, the most recent update wins, with status priority breaking ties.

```toml
[assistant]
backend = ["codex_desktop", "opencode_cli", "vscode_copilot", "claude_code"]

[codex]
home = "~/.codex"

[opencode]
db_path = "~/.local/share/opencode/opencode.db"

[vscode]
user_dir = "~/Library/Application Support/Code"
```

`vscode_copilot` uses the platform VS Code user data dir by default (`Code`,
`Code - Insiders`, or `VSCodium`), which `[vscode] user_dir` overrides. Status
mapping: an open agent turn or tool execution means `working`, a recently
completed turn is `done`, and stale or missing sessions are `idle`. The
reader maps unanswered SDK `permission.requested` events to `permission_required`
(the `?` badge), until a matching `permission.completed` event or the tool/turn
ends. Pending approvals take priority over other activity. `needs_input` is
not currently emitted by this backend.

`codex_desktop` remains the default for existing configs. `opencode_cli`
passively reads OpenCode state without launching `opencode` or requiring
`opencode serve`. `pixelpet run` and `pixelpet status` also accept
`--assistant-backend` (repeatable for multiple backends), `--opencode-db-path`,
and `--vscode-user-dir` for temporary overrides.

On macOS, PixelPet reads the Codex Desktop approval events under
`~/Library/Logs/com.openai.codex`. A pending command approval shows the same
approval animation as OpenCode. The indicator clears when the request is
answered or the turn ends. When Desktop logs are unavailable, PixelPet infers
approvals from the Codex rollout as before.

OpenCode status mapping uses the existing PixelPet states:

- pending OpenCode tool approval -> `permission_required`
- running assistant or tool activity -> `working`
- recently completed assistant message -> `done`
- assistant error or abort -> `failed_offline`
- no active or recent session -> `idle`

See [AGENTS.md](AGENTS.md) for implementation guidance, [ideas.md](ideas.md) for the backlog and [plan.md](plan.md) for the original design.

### Now Playing

Choose `pixel1 now_playing`, `pixel2 now_playing` or `scripts/select_display.sh wide now_playing` to show the active macOS system Now Playing session (Music, Spotify, browsers and other media apps). Install the system metadata reader with `brew install media-control`. The active application's icon identifies the source. When a matching YouTube tab is detected in Safari or a supported Chromium browser, the YouTube icon is shown instead; macOS may request browser automation permission. Artwork supplied by the active player appears beside the title and artist on Wide and above them on square panels. Text scrolls when needed, with a playback indicator and a progress bar showing how much of the track has played. The active player must publish media information to macOS Now Playing.
