# feat: vscode_copilot assistant backend

> Historical design notes. The VS Code backend now reads transcripts, chat sessions and empty-window sessions. See the [README](README.md) for current setup and behavior.

Add a third assistant state backend to PixelPet that watches VS Code Copilot
agent-mode sessions (the `copilot-agent` JSONL transcripts). It reflects the
same architecture as `opencode_state.py` / `codex_state.py`: a `StatusReader`
that returns one `StatusSnapshot` per poll.

## Data source

VS Code changed where it stores Copilot sessions, so the reader supports these sources:

- **Agent-host SDK sessions:** `<User>/globalStorage/agent-host.db` links
  `chats_v2.provider_data.sdkSessionId` to
  `~/.copilot/session-state/<sdkSessionId>/events.jsonl`. The reader joins
  `sessions_v2` to include only VS Code's `copilotcli` chats, excluding archived
  or tombstoned chats and unrelated standalone CLI sessions. Titles come from
  the catalog; additional metadata comes from `~/.copilot/session-store.db`.
- **Primary (legacy):** Copilot agent transcripts, per-workspace JSONL files:
  `<User>/workspaceStorage/<hash>/GitHub.copilot-chat/transcripts/<sessionId>.jsonl`
  (glob `*/GitHub.copilot-chat/transcripts/*.jsonl` under `<User>/workspaceStorage`).
- **Mutation log (current):** `<User>/workspaceStorage/<hash>/chatSessions/<sessionId>.jsonl`,
  a `{"kind":N,"k":[...],"v":...}` op log; `read_copilot_session_state` replays
  the ops into a session snapshot. Kinds `0/1/2` set a snapshot / scalar / array.
- **Empty-window snapshots:** `<User>/globalStorage/emptyWindowChatSessions/<sessionId>.jsonl`
  - a single `{"kind":0,"v":{...}}` session snapshot.
- **Metadata enrichment:** `<User>/globalStorage/github.copilot-chat/session-store.db`
  `sessions` table (id, cwd, repository, agent_name, summary, updated_at) keyed by
  session id == file stem. Yields real titles, workspaces, and agent names.
- Files are deduped by session id, newest mtime wins; `snapshot_events` maps the
  state's `requests` / `toolInvocationSerialized` / `modelState.completedAt` into the
  same event shape the legacy parser emits.
- `<User>` resolution: `VSCODE_USER_DIR` env -> `--vscode-user-dir` -> platform
  default (`~/Library/Application Support/Code`, `~/.config/Code`,
  `%APPDATA%\Code`) with `Code - Insiders` / `VSCodium` fallbacks.

### Transcript event schema (verified on real data, `producer: "copilot-agent"`)

```
session.start          { data: { sessionId, version, producer, startTime, context{cwd} } }
user.message           { data: { content } }
assistant.turn_start   { data: { turnId } }
assistant.message      { data: { messageId, content, toolRequests[ {toolCallId,name,arguments} ] } }
tool.execution_start   { data: { toolCallId, toolName, arguments } }
tool.execution_complete{ data: { toolCallId, success, result } }
permission.requested  { data: { requestId, permissionRequest: { kind, toolCallId } } }
permission.completed  { data: { requestId, toolCallId, result, decisionSource } }
assistant.turn_end     { data: { turnId } }
```

Every entry has `id`, ISO `timestamp`, `parentId`.

### Session-state schema (chatSessions / emptyWindowChatSessions)

A snapshot `v` holds `requests[]`; each request carries `timestamp`,
`responseTimestamp`, `message.text`, a `response[]` of text values and
`toolInvocationSerialized` items (`toolCallId`, `toolId`,
`isComplete`), and `modelState.completedAt`. Work is `in progress` while any
tool lacks `isComplete` or the latest request has no `completedAt`; a request
with `completedAt` maps to a closed turn (`DONE`). Non-empty `pendingRequests`
signal queued agent work (`WORKING`).

## Status inference

- **Pending permission:** `permission.requested` without a matching
  `permission.completed` (by `requestId`) -> `PERMISSION_REQUIRED` / `NEEDS APPROVAL`.
  Tool completion, turn completion, or session shutdown clears obsolete requests.
  Pending approvals do not expire with the activity window and take priority
  over other sessions, using the existing `?` badge.
- **Open turn:** last `assistant.turn_start` has no matching `assistant.turn_end`.
- **Open tool:** a `tool.execution_start` without a matching `tool.execution_complete`
  (matched by `toolCallId`).
- Within `active_window_seconds`, open turn or open tool -> `WORKING`.
  Activity mapping (reuses `codex_state.activity_for_command`):
  - `run_in_terminal` / `bash` -> `activity_for_command(arguments)`
  - `apply_patch` / `create_file` / `edit_file` / `write_file` / `delete_file` -> PATCHING
  - `read_file` / `list_dir` / `file_search` / `grep_search` -> READING FILES
  - `web_search` / `fetch_webpage` -> SEARCHING WEB
  - `github-*` (MCP) -> CHECKING GITHUB
  - anything else -> USING TOOL
- Latest turn closed within `done_timeout_seconds` -> `DONE`.
- No open/recent work -> `IDLE`.
- State dir unreadable / no transcripts dir -> `FAILED_OFFLINE`.

Sessions are ordered by latest activity (max of file mtime / newest event /
session-store `updated_at`); the most recent active session wins.

## Known limitation

The `vscode_copilot` backend does not currently map conversational input prompts
to `needs_input`. Approval detection requires the SDK permission events; older
session snapshots continue to provide tool and turn status only.

## Files

| File | Change |
|---|---|
| `src/pixelpet/vscode_state.py` | NEW - reader + session model + summarize + parsers |
| `src/pixelpet/config.py` | backend registry, aliases, `vscode_user_dir`, `[vscode]` table |
| `src/pixelpet/daemon.py` | `state_reader_for_config`, `reader_signature` |
| `src/pixelpet/cli.py` | `--vscode-user-dir` on `run` / `status` |
| `README.md` | backend docs |
| `tests/test_vscode_state.py` | NEW - fixture-driven reader tests |
| `tests/test_config.py`, `tests/test_cli.py` | backend + flag wiring |

## Config shape

```toml
[assistant]
backend = "vscode_copilot"   # aliases: vscode, vscode-copilot, copilot

[vscode]
user_dir = "~/Library/Application Support/Code"
```

## Verification

```bash
PYTHONPATH=src python -m unittest discover -s tests
PYTHONPATH=src python -m pixelpet.cli status --assistant-backend vscode_copilot --dry-run
```

## Token usage overlay

The marquee overlay now shows summed `promptTokens` + `completionTokens` per
session (Option B), read from `chatSessions` / `emptyWindowChatSessions`
mutation logs via `session_tokens`. This required fixing `_set_path` so int
keys replay into the `requests` list (previously the list was destroyed,
yielding `{}`). Legacy transcripts and `session-store.db` carry no usage, so
those sessions show no overlay.
