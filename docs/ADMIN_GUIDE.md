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
