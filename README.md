# PixelPet

PixelPet is a small Python daemon that shows assistant status on a 32x32 iPixel/MT LED display.

It reads local Codex Desktop or OpenCode CLI state, selects a status, and sends the matching pet GIF to the display with `pypixelcolor`.

The default config lives at `config.toml` next to `pyproject.toml`.

## Quick Start

Generate the built-in Dino assets:

```bash
python scripts/generate_builtin_dino.py
```

Generate the built-in HAL assets:

```bash
python scripts/generate_builtin_hal.py
```

Run without hardware:

```bash
PYTHONPATH=src python -m pixelpet.cli run --dry-run
```

Print the current inferred assistant status once:

```bash
PYTHONPATH=src python -m pixelpet.cli status
```

Validate a pet pack:

```bash
PYTHONPATH=src python -m pixelpet.cli pets validate dino
```

Run against a display:

```bash
PYTHONPATH=src python -m pixelpet.cli run --address AA:BB:CC:DD:EE:FF --pet dino
```

Send one status GIF and exit:

```bash
PYTHONPATH=src python -m pixelpet.cli run --address AA:BB:CC:DD:EE:FF --pet dino --once
```

Force a specific status for display testing:

```bash
PYTHONPATH=src python -m pixelpet.cli show needs_input --address AA:BB:CC:DD:EE:FF --pet dino
```

Force a status with a marquee message:

```bash
PYTHONPATH=src python -m pixelpet.cli show working --message "BUILDING HAL MARQUEE" --dry-run
```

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

On macOS, `bash scripts/select_display.sh 1` or `bash scripts/select_display.sh 2`
selects the device persistently and starts a background daemon if needed.
Append a theme name (`classic`, `bars`, `minimal`, `dusk`, `jumbo`, `ember`, `battery`, `orbit`, `hal`, `bot`, `radar`, `peaks`, `lighthouse`, `jelly`, `rocket`, `cat`, `terminal`, `reactor`, or `signal`) to select a
layout manually. Manual selection lasts until `bash scripts/select_display.sh auto`.
Automatic mode follows the Mac's local clock and reads device, brightness and
theme from `[schedule.day]` and `[schedule.night]`. Keep hot reload enabled
for transitions and live edits. The upper percentage is the short window,
the lower one is weekly. Each countdown sits under its percentage.

The animated themes follow Codex Desktop. HAL shows remaining percentages
beside its eye, with H for the short window and W for the week. In `bot`,
`radar`, `peaks`, `lighthouse`, `jelly`, `rocket` and `cat`, activity appears above the animation and remaining
percentages below (short window first). Idle frames label both limits.

The `terminal`, `reactor` and `signal` themes use HAL's badge and quota column.
The top line scrolls the current status, working activity and thread title.
The artwork changes for idle and active turns. A question mark signals an
approval, an exclamation mark requests input, X indicates failure and OK
marks completion.

The rate-limit mode displays the percentage **remaining** in the Codex hourly
and weekly quotas, with a color-coded bar for each. The hourly label follows
the actual window reported by Codex (for example, `5H`). It refreshes when Codex
records updated account limits in local rollout logs. The row marked `R` under
each percentage counts down to the next reset, updating every minute (for
example, `2H05M` or `6D03:05` for days, hours and minutes). Unavailable limits
and windows whose last reported reset time has passed are displayed as `--%`
until Codex reports a new value. The countdown shows `NOW` once the reported
reset time is reached.

To inspect both values without connecting to a display:

```bash
pixelpet status --mode rate_limits
```

The recommended playback mode is `playback = "gif"`. PixelPet keeps marquee
GIFs small with `scroll_step_px` and `max_frames`, because very long GIFs can be
slow or unreliable on the display. Generated GIFs also end with a few clean
marquee-lane frames, so hardware that holds the final frame does not freeze on
partial text. `replay_gifs = true` re-sends an unchanged GIF after that GIF's own
duration elapses. `playback = "stream"` is available as a debugging fallback,
but it sends a full PNG per frame over BLE and is slow.

Marquee sources in `config.toml`:

```toml
source = "thread_title" # active assistant thread/session title
source = "reason"       # status reason, such as approval/input text
source = "activity"     # compact activity, such as RUNNING TESTS or PATCHING
source = "status"       # short labels like WORK, INPUT, APPROVE
source = "thread_id"    # short active thread id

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
gone to green on done. While working, the badge color follows the active agent:
blue for `vscode_copilot`, red for `codex_desktop`, orange for `opencode_cli`.

### Cost / token overlay

The bottom of the marquee shows usage for the active agent under `show_cost = true`:

- `opencode_cli` shows a dollar `cost` (e.g. `0.42` → `0` / `42`).
- `codex_desktop` shows raw token count from the Codex `threads.tokens_used`
  column (e.g. `37,394` → `37` / `K`).
- `vscode_copilot` shows the total prompt + completion tokens summed from the
  session request records (`chatSessions` / `emptyWindowChatSessions`), e.g.
  `21,179` → `21` / `K`.

Overlay values are folded into the rendered GIF cache key, so a new cost or token
count re-renders instead of replaying a stale GIF.

## Cost / Usage Display

A 2-line slot below the badge (x=0, y1=10, y2=16) shows per-session usage:

| Backend | Line 1 | Line 2 | Example |
|---------|--------|--------|---------|
| OpenCode | Dollars | Cents | `12` / `34` ($12.34) |
| Codex | Mantissa | Unit | `1.5` / `M` (1.5M tokens) |
| VS Code Copilot | Mantissa | Unit | `21` / `K` (21K tokens) |

Token abbreviation:

| tokens_used | Line 1 | Line 2 |
|-------------|--------|--------|
| 0–999 | `###` | ` ` |
| 1K–9,999 | `#.#` | `K` |
| 10K–999K | `###` | `K` |
| 1M–9.9M | `#.#` | `M` |
| 10M+ | `###` | `M` |

Controlled by `show_cost` under `[marquee]` (default `true`). The display
disappears when the value is zero or unavailable.

## Assistant Backends

PixelPet supports three assistant state backends:

- `opencode_cli`: reads the local OpenCode SQLite database directly, across all unarchived OpenCode sessions.
- `vscode_copilot`: reads VS Code Copilot agent-mode session state. VS Code
  stores live sessions in `workspaceStorage/<hash>/chatSessions/*.jsonl`
  (mutation logs) and `globalStorage/emptyWindowChatSessions/*.jsonl`
  (snapshots); legacy sessions live in
  `workspaceStorage/<hash>/GitHub.copilot-chat/transcripts/*.jsonl`. All three
  are read under the VS Code user data directory, enriched with session metadata
  from `globalStorage/github.copilot-chat/session-store.db`.

Select the backend in `config.toml`. `backend` accepts one name or a list to
watch several at once (the most recently active session wins):

```toml
[assistant]
backend = "codex_desktop"   # single: codex_desktop | opencode_cli | vscode_copilot
# or watch several backends at once:
backend = ["codex_desktop", "opencode_cli", "vscode_copilot"]
```

[codex]
home = "/Users/martin/.codex"

[opencode]
db_path = "/Users/martin/.local/share/opencode/opencode.db"

[vscode]
user_dir = "/Users/martin/Library/Application Support/Code"
```

### Dual backend (cycles between both)

```toml
[assistant]
backend = ["codex_desktop", "opencode_cli"]

[codex]
home = "/Users/martin/.codex"

[opencode]
db_path = "/Users/martin/.local/share/opencode/opencode.db"
```

With dual backends, the pet polls both each tick and shows whichever has the
most active status (highest priority, then most recent).

TOML string values must be quoted. Use `backend = "opencode_cli"`, not
`backend = opencode_cli`.

`vscode_copilot` uses the platform VS Code user data dir by default (`Code`,
`Code - Insiders`, or `VSCodium`), which `[vscode] user_dir` overrides. Status
mapping: an open agent turn or tool execution means `working`, a recently
completed turn is `done`, and stale or missing sessions are `idle`. The
transcripts record no pending-approval or waiting-input marker, so
`vscode_copilot` never emits `permission_required` or `needs_input`.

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

See [plan.md](/Users/martin/Documents/PixelPet/plan.md) for the design details.
