# DayZAIPuppet Admin and Player Guide

## What the plugin does

`@DayZAIPuppet` is a server-only DayZ mod (no client mod files required) plus a Python LLM controller.
It binds to an allowlisted connected player (or spawns standalone AI players) and exports live state to
`$profile:DayZAIPuppet/state.json` every 2 seconds. A command bridge on the server applies actions from
`$profile:DayZAIPuppet/command.json` on a 0.25s timer.

## BattlEye EULA auto-accept

Run before launching a Proton client so BattlEye never pops an EULA or privacy prompt:

```bash
python3 tools/accept_battleye_eula.py            # auto-discovers Flatpak and native Steam prefixes
python3 tools/accept_battleye_eula.py --json     # machine-readable output
python3 tools/accept_battleye_eula.py --prefix /path/to/compatdata/221100/pfx
```

The script is idempotent. It sets `UserConsentReceived=1` in `AppData/Local/BattlEye/dayz`, `DoNotAsk=1` in
`Privacy/dayz`, caches the official EULA text as `dayz-en-US.txt` / `dayz-en.txt`, and sets `PrivacyBox=2`
in `BELauncher.ini` while preserving unrelated keys. A helper wrapper `start-client.sh` runs it before launch.

## Hot-reloaded admin config (`$profile:DayZAIPuppet/config.json`)

Reloaded every 5 seconds without restarting the server:

| Key | Default | Admin purpose |
| --- | --- | --- |
| `bridgeEnabled` | `true` | Live kill switch. `false` halts all bridge movement and ignores commands immediately. |
| `allowAnyClient` | `true` | Set `false` on public servers so only allowlisted identities are bound. |
| `allowedIds` | `[]` | List of SteamID64 strings (`GetPlainId()`) or hashed database IDs (`GetId()` from RPT). |
| `maxCommandDistance` | `60.0` | Caps per-command travel meters (clamped to 5..200) to stop runaway LLM moves. |
| `autoEscapeWater` | `true` | Automatically steers a swimming/wading player uphill out of water toward dry land. |
| `logCommands` | `true` | Set `false` on busy servers to silence per-command script log lines. |
| `exportInterval` | `2.0` | State export period in seconds. |
| `spawnStandalone` | `false` | Server-only standalone dummy player (no client needed) when `true`. |

Safety on terrain steps: on land (`y >= 1.2`) the bridge refuses steps onto low/water ground or steep drops.
If already in water (`y < 1.2`) it only steps onto equal or higher ground so swimmers climb ashore.

## Agent goal and prompt (hot-reloadable)

Controller settings (`Settings` env vars):

- `AGENT_GOAL` / `AGENT_EXTRA_PROMPT`: baseline goal and extra instructions.
- `AGENT_GOAL_FILE`: JSON `{"goal": "...", "prompt": "..."}` (or plain text goal) re-read live on mtime change.
- `NAV_TARGET_NAME`: landmark name (for example `Tisy Military Base`) or `NAV_TARGET_X` / `NAV_TARGET_Z` for GPS telemetry.
- `DECISION_LOG_FILE`: path to append a JSONL audit record per tick (goal, vitals, stance, hands item,
  `last_action_result`, LLM actions, and bridge command sent). Suitable for dashboards and post-run review.
- `BRIDGE_COACH_ENABLED`: `true` enables critical eat/drink/heal/close-defense reflexes alongside the LLM.
- `PLANNER_BASE_URL`: OpenAI-compatible endpoint (for example Mac Studio `http://192.168.2.9:8331/v1`).
  `VISION_EVERY_N_TICKS=0` runs 100% planner ticks; `>0` runs cloud vision every Nth tick.

## Available bridge actions for LLM and tools

`move` (with `heading_bearing` for continuous compass steering), `look` (throttled to prevent spin loops),
`stop`, `stance` (`stand`/`crouch`/`prone`), `equip` (`item` or `""` for best weapon), `loot` (real inventory
transfer via `TakeEntityToTargetInventory`), `drop`, `attack` (melee with weapon, auto-equip from inventory),
`shoot` (engine `TryFireWeapon` toward nearest zombie), `eat` (vanilla stomach `Consume` + energy), `drink`
(hydration), and `heal` (bandage bleeding removal + `AddHealth`). Each action updates `last_action_result`
in `state.json` so the agent or admin tool can see success or failure reasons.

## Further improvements to prioritize

1. Multi-bot registry: track `map<int, ref BotContext>` for multiple standalone or bound players, with per-bot
   `state_<id>.json` and `command_<id>.json` so 10-50 bots can run at once. Mac Studio llama-server pool can serve
   one text planner per bot slot concurrently.
2. Local HTTP admin API + dashboard in Python (bound to 127.0.0.1 or LAN with token auth): endpoints for
   `GET /bots`, `POST /bots/{id}/goal`, `POST /bots/{id}/pause`, `POST /bots/{id}/command`, plus a live web map
   with trails and camera thumbnails. Prefer this over engine chat hooks, which are not cleanly exposed in `MissionServer`.
3. Curriculum goals and scoring: modular goals (loot a knife, bandage a wound, kill 3 infected with melee,
   travel to checkpoint without damage) with progress counters exported to `state.json` and reward lessons
   persisted in experience memory so agents learn faster across runs.
4. Durable bot identity: per-bot loadout templates and spawn zones in config, plus safe zones / no-go zones
   (avoid bases or water polygons) enforced by the server step guard.
5. Expansion AI coexistence: run Expansion AI for ambient NPC combat and use `@DayZAIPuppet` only for the
   LLM-controlled puppets so scripted combat scales to dozens of NPCs while LLMs steer the main actors.

## Curriculum mode (progress-tracked goal sequences)

Set `CURRICULUM_ENABLED=true` (optionally `CURRICULUM_FILE=/path/to/curriculum.json`) to replace single-goal
prompting with an ordered sequence of stages that advance automatically when their condition is met.
This fixes the observed post-kill loop where the LLM kept attacking after `zombies_killed` reached 1.

Stage kinds and fields:
- `equip_weapon`: completes when `hands_item` holds a melee/utility tool (or `item_types` prefix match).
- `kill_zombies`: completes after `zombies_killed` increases by `target_count` from stage entry baseline.
  Set `spawn_zombie: true` to have the engine emit a `spawn_zombie` bridge command whenever no tracked
  training zombie is alive (20s engine-wide spawn cooldown, skipping LLM on spawn ticks). Bridge
  `spawn_zombie` also gives a `KitchenKnife` if hands are empty.
- `reach_point`: completes within `radius` of `(x, z)`. Planner prompts get `checkpoint_bearing` and
  forward `move` commands steer toward the checkpoint bearing via `heading_bearing`.
- `vitals_min`: completes when `water` and/or `energy` reach `min_water` / `min_energy`.
- `survive_time`: completes after `duration_s` seconds of wall time on stage.

Behavior:
- Every tick exposes `curriculum_stage` and `curriculum_progress` to the planner prompt and appends
  them to `decisions.jsonl` audit records (`curriculum_stage`, `curriculum_progress`).
- Completing a stage calls `memory.record_success("curriculum", position, details=...)` so subsequent
  prompts include the success lesson nearby, then immediately advances to the next stage's goal/prompt.
- Repeated `blocked` results with minimal movement (3 ticks) trigger an alternating +-90 degree sidestep
  `move` with `heading_bearing` and skip the LLM that tick so the sidestep is not overwritten.
- Once all stages complete, the controller writes `stop` and, with `CURRICULUM_STOP_ON_COMPLETE=true`
  (default), sets `_running = False` so `run()` shuts down cleanly.
- `SERVER_STATE_MAX_AGE_S` (default 15s, 0 disables) marks a stale `state.json` as `connected=False` so
  a dead server never keeps the controller running on old state. Dead puppets (`health <= 0`) skip LLM
  calls, send `stop` in bridge mode, and record death once per death transition.

Example JSON:
```json
{
  "stages": [
    {"id": "approach", "kind": "reach_point", "goal": "Walk to checkpoint", "x": 14040, "z": 13310, "radius": 8},
    {"id": "kill1", "kind": "kill_zombies", "goal": "Kill 1 training zombie with melee", "target_count": 1, "spawn_zombie": true},
    {"id": "regroup", "kind": "survive_time", "goal": "Stand still and recover briefly", "duration_s": 10}
  ]
}
```

## Live runtime admin endpoints and voice loop

Run the continuous live player with `python -m dayz_ai_puppet.live` (systemd unit `dayz-ai-puppet.service`).
It never exits on its own (no demo duration by default) and supervises `dayz-ai-server.service` plus the
Proton DayZ client on Xvfb `:99`.

- Status: `curl -s http://127.0.0.1:8765/status`
- Make puppet say a line in game: `curl -s -X POST http://127.0.0.1:8765/speak -H 'Content-Type: application/json' -d '{"text":"Friendly survivor, got water?"}'`
- Simulate a nearby player speaking to test STT -> LLM reply -> TTS -> DayZ mic:
  `curl -s -X POST http://127.0.0.1:8765/test_player_voice -H 'Content-Type: application/json' -d '{"text":"Hey Frost, got any food?"}'`

Voice audio path: Piper TTS -> `dayz_ai_voice_sink` -> `.monitor` -> `dayz_ai_voice_src` (remap source)
-> DayZ Pulse capture stream -> XTEST-held `o` push-to-talk -> DayZ VOIP. Whisper tiny on CPU transcribes
incoming audio from DayZ's output monitor in background threads. See `live_runtime.jsonl` in
`$profile:DayZAIPuppet/` for an audit log of policy moves, LLM actions, launches, and respawn clicks, and
`data/live_status.json` for periodic status snapshots. Voice transcripts are appended to
`/tmp/dayz-voice-*/voice_history.jsonl` (the active work dir is per service start).

## Server-side bots (Option A) on port 8766

- List bots and conversation feed: `curl -s http://127.0.0.1:8766/status`
- Post a bot line: `curl -s -X POST http://127.0.0.1:8766/speak -H 'Content-Type: application/json' -d '{"bot":"Breeze","text":"Anyone near the church?"}'`
- Scale bot count live: edit `/var/home/a/dayz-server/profiles/DayZAIPuppet/bots.json` (`count`: 0-8, or `enabled: false` to clear). Server applies within ~10s and Python `dayz-ai-bots.service` follows within ~5s. No restart needed.

## Scaled bot monitoring

`curl -s http://127.0.0.1:8766/status` includes `sim_rate` (1.0 = server real-time), `server_move_ticks_per_s` (~4.0 nominal), `llm_pool` per-endpoint latency/failure stats, and `pending_cmds`. Time series: `$profile:DayZAIPuppet/bots/metrics.jsonl`. LLM pool failover endpoints configured with `PLANNER_EXTRA_BASE_URLS` (comma-separated base URLs).

### Testing human negotiation with bots

`curl -s -X POST http://127.0.0.1:8766/human_say -H 'Content-Type: application/json' -d '{"text":"Ember, want to form an alliance and stick together?","from":"Drew","to_bot":"Ember"}'` then watch `curl -s http://127.0.0.1:8766/status` for `relationships`, `active_alliance`, and `social` replies (also delivered to in-game chat via ChatMP for the matching human identity when connected). Or type in game chat (`Enter`) within 90m of bots.
