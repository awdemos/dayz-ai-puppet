# DayZ AI Puppet

Embodied AI agent for DayZ — sees through a puppet client, thinks with Kimi 2.6 Vision, acts via input injection.

## Architecture

```
┌─────────────────┐     ┌──────────────────┐     ┌─────────────────┐
│  DayZ Client    │     │  AI Controller   │     │  Kimi 2.6       │
│  (Windows)      │◄───►│  (Python)        │◄───►│  Vision API     │
│                 │     │                  │     │  (Moonshot AI)  │
└─────────────────┘     └──────────────────┘     └─────────────────┘
        ▲                        ▲
        │                        │
        ▼                        ▼
┌─────────────────┐     ┌──────────────────┐
│  Screen Capture │     │  DayZ Server Mod │
│  (mss)          │     │  (Enforce Script)│
└─────────────────┘     └──────────────────┘
```

Three components work together:

1. **AI Controller (Python)** — Captures screenshots, sends them to Kimi 2.6 Vision API, parses JSON actions, injects keyboard/mouse input into the DayZ client
2. **DayZ Server Mod (Enforce Script)** — Spawns and tracks an AI player entity on the server, exports game state (health, inventory, position, nearby entities) to a JSON file
3. **Kimi 2.6 Vision API** — Multimodal LLM that receives screenshots + game state text and returns survival decisions as JSON

### Decision Hierarchy

- **Reflexes** (hardcoded, sub-100ms): Prone when shot, melee when infected is close, heal when low health
- **LLM Strategy** (Kimi 2.6, ~2s): All other decisions — movement, looting, navigation, combat tactics
- **Experience Memory** (RAG): Records deaths and successes; injects relevant past lessons into prompts based on geographic proximity

## Project Status

**This is untested, experimental code.** It has not been validated against a running DayZ instance. The project includes unit tests (76 passing) for the Python modules with mocked I/O, but no integration or end-to-end testing has been performed. The DayZ server mod has not been compiled or tested in-game.

Use at your own risk. Expect bugs, missing edge cases, and API incompatibilities.

## Setup

### What You Need

| Requirement | Why | Where |
|-------------|-----|-------|
| **Python 3.11+** | Runs the AI controller | [python.org](https://python.org) or Windows Store |
| **Windows** | `pydirectinput` only works on Windows for input injection | — |
| **[uv](https://docs.astral.sh/uv/)** (recommended) or pip | Package manager | `pip install uv` |
| **DayZ** (Steam) | The game the AI plays | [Steam Store](https://store.steampowered.com/app/221100/DayZ/) |
| **DayZ server** | Hosts the `@DayZAIPuppet` mod | Local or rented |
| **Kimi API key** | Access to the Kimi 2.6 Vision model | [platform.moonshot.cn](https://platform.moonshot.cn) |

> **No Windows?** You can develop and run tests on Linux/macOS — just can't inject input into a DayZ client without Windows. Set `KIMI_API_KEY` to test the agent's decision-making without a game.

---

### Step 1: Get a Kimi API Key

1. Go to [platform.moonshot.cn](https://platform.moonshot.cn) and create an account
2. Navigate to **API Keys** in the dashboard
3. Click **Create new key** and copy it
4. You'll need this for the `.env` file in Step 3

The free tier includes enough credits for testing. The API uses the OpenAI-compatible format, so the project talks to it via the standard `openai` Python SDK.

---

### Step 2: Install the AI Controller

```bash
# Clone the repo
git clone https://github.com/awdemos/dayz-ai-puppet.git
cd dayz-ai-puppet

# Install dependencies (using uv — recommended)
uv venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Linux/macOS (for dev/testing only)
uv pip install -e ".[dev]"

# Or with plain pip
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

Verify the install:

```bash
python -c "import dayz_ai_puppet; print('OK')"
# Should print: OK

python -m dayz_ai_puppet --help
# Should print CLI usage
```

Run the test suite:

```bash
python -m pytest tests/ -v
# All 76 tests should pass
```

---

### Step 3: Configure

```bash
cp .env.example .env
```

Edit `.env` — the only required setting is your API key:

```ini
KIMI_API_KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxx
```

Everything else has sensible defaults. See the full [configuration table](#configuration) below.

---

### Step 4: Install the DayZ Server Mod

The server mod runs on your DayZ server (not the client machine). It spawns an AI-controlled player and writes its state (health, position, inventory, nearby entities) to a JSON file the Python controller reads.

**Install on the server:**

1. Copy the entire `server-mod/@DayZAIPuppet/` folder to your DayZ server's mod directory:
   - Typically: `C:\Program Files (x86)\Steam\steamapps\common\DayZServer\`
   - The `@DayZAIPuppet` folder should sit alongside other `@ModName` folders

2. Add the mod to your server's startup parameters:
   ```
   -mod=@DayZAIPuppet
   ```
   If you already have mods: `-mod=@OtherMod;@DayZAIPuppet`

3. Start (or restart) the DayZ server

**Configure the AI player** (optional):

Create a config file at the server's profile directory. On a typical DayZ server this is:

```
C:\Users\<username>\AppData\Local\DayZ\profiles\DayZAIPuppet\config.json
```

Or on a dedicated server: `<server-root>\profiles\DayZAIPuppet\config.json`

```json
{
  "spawn_position": [6000, 0, 6000],
  "export_interval_seconds": 2,
  "starter_loadout": ["Rag", "Flashlight", "Battery9V"]
}
```

| Field | Default | Description |
|-------|---------|-------------|
| `spawn_position` | `[6000, 0, 6000]` | X, Y, Z coordinates to spawn the AI player (near the center of Chernarus) |
| `export_interval_seconds` | `2` | How often the mod writes `state.json` |
| `starter_loadout` | `["Rag", "Flashlight", "Battery9V"]` | Items to put in the AI player's inventory on spawn |

The mod writes player state to `$profile:DayZAIPuppet/state.json` continuously. This is how the Python controller knows the AI's health, position, and surroundings.

---

### Step 5: Connect the Controller to the Server State

The Python controller needs to read the state file the server mod produces. Two options:

**Option A: Shared file (simplest — server and controller on same machine)**

Set `SERVER_STATE_FILE` in `.env` to the path where the mod writes `state.json`:

```ini
SERVER_STATE_FILE=C:\Users\you\AppData\Local\DayZ\profiles\DayZAIPuppet\state.json
```

**Option B: File sync / network share (server and controller on different machines)**

Use a network share, SMB mount, or a tool like `rsync`/`syncthing` to make the server's `state.json` accessible to the controller machine, then point `SERVER_STATE_FILE` at it.

---

### Step 6: Run

Start DayZ on the client machine, load into the server where the mod is installed, then run the controller:

```bash
python -m dayz_ai_puppet
```

The controller will start the see-think-act loop:
1. Captures a screenshot of the DayZ window
2. Reads the AI player's state from the server mod
3. Checks hardcoded reflexes (being shot → go prone, infected nearby → attack, low health → heal)
4. Sends the screenshot + state to Kimi 2.6 Vision API for a decision
5. Executes the returned actions (movement, looking, interacting, etc.)
6. Repeats every 2 seconds (configurable via `TICK_RATE`)

Press `Ctrl+C` to stop. The controller handles graceful shutdown — it releases all held keys.

#### CLI Options

```
python -m dayz_ai_puppet [OPTIONS]

--config PATH       Path to .env file (default: .env)
--tick-rate FLOAT   Seconds between decision cycles (default: 2.0)
--log-level LEVEL   DEBUG, INFO, WARNING, ERROR (default: INFO)
--no-reflexes       Disable hardcoded combat reflexes
--monitor INT       Monitor index for screen capture (1=primary)
```

#### Quick Test Without DayZ

To verify the AI controller can talk to the Kimi API without needing DayZ running:

```bash
python -c "
from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.agent.kimi import DayZAgent

s = Settings()  # reads from .env
agent = DayZAgent(s)
# Test with a dummy state — no screenshot
state = {'health': 1.0, 'position': [6000, 0, 6000]}
print('Agent initialized. API key loaded:', bool(s.kimi_api_key))
"
```

---

### Troubleshooting

| Problem | Fix |
|---------|-----|
| `ModuleNotFoundError: No module named 'dayz_ai_puppet'` | Make sure you ran `pip install -e ".[dev]"` and activated the venv |
| `RuntimeError: pydirectinput requires Windows` | Input injection only works on Windows. You can test everything else on Linux/macOS |
| `openai.AuthenticationError` | Check your `KIMI_API_KEY` in `.env` is correct |
| `openai.RateLimitError` | You're hitting Kimi API limits. Increase `TICK_RATE` (e.g., 3.0 or 5.0) |
| Controller starts but DayZ doesn't react | Make sure DayZ is the focused window. The controller sends input to whatever window is active |
| No state.json from server mod | Check the mod is loaded: look for `@DayZAIPuppet` in the server's startup log. Verify the config path exists |
| Tests fail on Linux | Some tests mock Windows-only modules — they should still pass. Run `python -m pytest tests/ -v` and check specific failures |

---

## Configuration

All settings are loaded from environment variables or a `.env` file. See `.env.example` for the full list.

| Variable | Default | Description |
|----------|---------|-------------|
| `KIMI_API_KEY` | *(required)* | Moonshot AI API key — get one at [platform.moonshot.cn](https://platform.moonshot.cn) |
| `KIMI_BASE_URL` | `https://api.moonshot.ai/v1` | API endpoint (don't change unless you know what you're doing) |
| `KIMI_MODEL` | `kimi-k2.6` | Model identifier |
| `TICK_RATE` | `2.0` | Seconds between decision cycles — increase if hitting API rate limits |
| `CAPTURE_WIDTH` | `1280` | Screenshot resize width (lower = faster API calls, less detail) |
| `CAPTURE_HEIGHT` | `720` | Screenshot resize height |
| `CAPTURE_MONITOR` | `1` | Monitor index for screen capture (1 = primary monitor) |
| `CAPTURE_QUALITY` | `85` | JPEG quality 1–100 (lower = smaller images, faster uploads) |
| `SERVER_STATE_URL` | `http://localhost:8080/ai-state` | HTTP endpoint for game state (if available) |
| `SERVER_STATE_FILE` | *(empty)* | File path to `state.json` from the server mod (fallback if HTTP unavailable) |
| `SERVER_STATE_TIMEOUT` | `5.0` | HTTP request timeout in seconds |
| `MEMORY_PATH` | `data/experience_memory.json` | Path to store learned experience (deaths, successes) |
| `MAX_SHORT_TERM_MEMORY` | `20` | Number of recent interactions kept in context |
| `REFLEX_ENABLED` | `true` | Enable hardcoded combat reflexes (prone when shot, attack infected, heal when low) |
| `REFLEX_MELEE_RANGE` | `3.0` | Distance in meters to trigger melee reflex on infected |
| `REFLEX_LOW_HEALTH_THRESHOLD` | `0.3` | Health fraction (0–1) below which the heal reflex triggers |
| `LANDMARK_DB_PATH` | `data/landmarks.json` | Path to custom landmark database (built-in Chernarus landmarks used if absent) |
| `LOG_LEVEL` | `INFO` | Logging verbosity: `DEBUG`, `INFO`, `WARNING`, `ERROR` |

---

## Module Reference

| Module | Description |
|--------|-------------|
| `config.py` | Environment variable configuration via pydantic-settings |
| `vision/capture.py` | Screen capture with mss, resize, base64 JPEG encoding |
| `input/controller.py` | Keyboard/mouse input injection via pydirectinput |
| `agent/kimi.py` | Kimi 2.6 Vision API client using OpenAI SDK |
| `agent/actions.py` | Action types, JSON parsing, parameter validation |
| `agent/prompts.py` | System prompt construction and game state formatting |
| `memory/experience.py` | Death/success recording with JSON persistence |
| `memory/vector_store.py` | Proximity-based and feature-based similarity search |
| `navigation/gps.py` | Chernarus landmark database, bearing/distance calculations |
| `reflexes/combat.py` | Hardcoded combat reflexes (prone, melee, heal) |
| `server/state_client.py` | HTTP/file game state polling with retry |
| `loop.py` | Main see-think-act loop |
| `__main__.py` | CLI entry point with signal handling |

## License

MIT

## Curriculum mode and stale-state guard (Linux live bridge)

The controller supports ordered curriculum goals (`CURRICULUM_ENABLED=true`, optional `CURRICULUM_FILE`)
that track real telemetry (`zombies_killed` deltas, position distance, `hands_item`, vitals, elapsed time),
auto-spawn training zombies with cooldown, auto-advance stage goals and prompts on completion, persist
success lessons via `ExperienceMemory.record_success`, sidestep repeated water/steep blocks, and stop
cleanly after the last stage (`CURRICULUM_STOP_ON_COMPLETE=true`). Dead puppets skip LLM calls and file
state older than `SERVER_STATE_MAX_AGE_S` (default 15s) is treated as disconnected. See
`docs/ADMIN_GUIDE.md` for the full stage schema and example JSON.

## Linux Live Survival and Voice Runtime (`dayz_ai_puppet.live`)

For continuous unattended DayZ play on Linux with a native local server and the mod JSON bridge, use the
refactored live runtime instead of the screenshot/Vision loop:

```bash
python -m dayz_ai_puppet.live            # runs until stopped (no demo exit)
python -m dayz_ai_puppet.live --duration 120   # optional bounded test run
```

Architecture (`src/dayz_ai_puppet/live/`):
- `supervisor.py` (`LiveRuntime`): keeps the local `DayZServer` and Proton DayZ client connected, places
  and focuses the DayZ window, and runs a 1.5s tick loop. The strategic LLM (`LivePlanner` on Mac Studio
  via `PLANNER_BASE_URL`) runs in a single-flight background thread so movement and reflexes never block
  waiting for the model. Handles death (Escape to open death menu, then click RESPAWN), main-menu kick
  warning dialogs (pixel-verified red OK button, then PLAY), stale Wine process cleanup, `cache_lock`
  cleanup, and frozen DayZ client detection (unchanged rendered frames for >28s while disconnected
  trigger a clean kill and relaunch).
- `policy.py` (`SurvivalPolicy`, `WaypointDirector`): deterministic priority arbiter for bleeding/low
  blood healing (`blood < 4400` or `bleeding` or `health < 65` with bandages/med), eating/drinking, close
  zombie defense within 7m, tracked training zombie pursuit, nearby loot, waypoint travel, and stuck
  escape steering (offsets from the last failed bearing). Junk car parts and items that recently failed
  loot transfer are skipped. Threats are read from flat `nearby_targets` strings (`"Zombie (4m NE)"`)
  exported by the server mod, with fallback to `nearby_entities` dicts.
- `bridge.py` (`ServerBridge`): single-writer atomic `command.json` writer with 32-bit-safe incrementing
  `seq`, `last_seq` and `move_remaining` telemetry from `state.json`.
- `voice.py` (`VoiceSystem`), `dialogue.py`, `planner.py` (`reply_speech`): full duplex voice loop:
  - Piper TTS runs in a persistent worker (`VOICE_TTS_PYTHON`, default Piper venv python).
  - Speech plays via `paplay` into a PipeWire null sink (`dayz_ai_voice_sink`) and is routed to DayZ's
    microphone through a `module-remap-source` (`dayz_ai_voice_src`, master `<sink>.monitor`). DayZ's
    Pulse `source-output` (`application.name = "DayZ"`) is moved to `dayz_ai_voice_src` every 20s.
  - Push-to-talk holds `VOICE_PTT_KEY` (default `o`, bound to `UAVoiceOverNet` as `kO` in
    `steamuser.dayz_preset_User.xml`) via XTEST (`xdotool keydown`/`keyup`) on the focused DayZ window.
  - Incoming audio is captured from the DayZ audio sink monitor via `parec`, segmented by energy VAD
    (min 1.2s speech, adaptive threshold), and transcribed by a persistent CPU Whisper worker
    (`/usr/bin/python3`, `VOICE_WHISPER_MODEL=tiny`). Hallucination filters drop repeated phrases, high
    compression-ratio text, and common music/caption boilerplate. Ambient capture replies are rate
    limited and yield to priority speech, and the puppet keeps moving while talking.
  - `LivePlanner.reply_speech` generates a 1-2 sentence in-character reply as survivor Frost, which is
    spoken over TTS with PTT.

### Loopback admin HTTP API (`127.0.0.1:8765`, `ADMIN_PORT`)

- `GET /status`: live state (connection, health, energy, position, mode, policy reason, voice
  `speaking`, `mic_routed`, `speak_count`, `stt_count`, `last_heard`, `last_spoken`, `errors`).
- `POST /speak` with `{"text": "..."}` (direct line) or `{"prompt": "..."}` (LLM-generated line): queue
  an in-game voice transmission.
- `POST /test_player_voice` with `{"text": "..."}`: synthesizes a simulated player question in a second
  Piper voice (`en_US-joe-medium`) and feeds it through the real Whisper -> LLM -> Piper -> DayZ mic loop.

### Headless Xvfb + Flatpak Steam setup (no physical monitor attached)

On XWayland with 0 RandR monitors, Proton WPF `DayZLauncher.exe` crashes in DPI monitor lookup and Steam
CEF fails. Use a native Fedora `Xvfb` binary on `:99` (never Builder's bundled Xvfb, which lacks GLX, and
never Weston headless XWayland, which dies via `-terminate` on last client disconnect):
- Fedora 44 packages `xorg-x11-server-Xvfb` and `xorg-x11-server-common` extracted to
  `/var/home/a/.local/opt/xvfb` run directly on host libs with GLX, XTEST, XFIXES, and 1 monitor.
- User systemd units (all enabled): `xvfb-99.service` (`:99` 1920x1080x24 `-ac -noreset`), 
  `steam-flatpak.service` (`DISPLAY=:99`, `WAYLAND_DISPLAY=`, `flatpak run --filesystem=/tmp/.X11-unix
  com.valvesoftware.Steam -silent`), `dayz-ai-server.service` (`start-server.sh`), and
  `dayz-ai-puppet.service` (`DISPLAY=:99`, `VOICE_INPUT_MODE=xtest`, `VOICE_PTT_KEY=o`,
  `PLANNER_BASE_URL=http://192.168.2.9:8331/v1`). `LaunchOptions` for app 221100:
  `PROTON_USE_XALIA=0 %command%`.

## Server-side Multi-Bots (Option A: `dayz-ai-bots.service`)

Multiple AI survivors run directly on the DayZ server as server-side `PlayerBase` entities (no extra
Steam clients, Steam accounts, Proton prefixes, or Xvfb windows). Each bot is spawned, moved, and
outfitted by `AIServerBot` (subclass of `AIPlayerManager` so per-bot movement, melee, loot, eat, drink,
and heal state stay isolated from the client puppet's `AIPlayerManager` singleton), coordinated by
`AIServerBots` on the server.

- Server config `$profile:DayZAIPuppet/bots.json` (hot-reloaded every 10s by `AIServerBots.TickBots`):
  `{"enabled": true, "count": 3, "originX": 10640.0, "originZ": 2420.0, "spreadMeters": 24.0}`.
  Change `count` (0 to 8) to scale bots up or down without restarting the server or Python service.
  Server writes active ids and names to `bots/manifest.json`.
- Per-bot files: `$profile:DayZAIPuppet/bots/<botId>/command.json` and `state.json` (with `nearby_targets`
  strings such as `"Player (24m SW)"` and `"Zombie (11m SE)"`), plus `audit.jsonl`.
- Dead bots are automatically respawned by the server mod after 15s. Bots ignore each other in combat
  (only attack zombies) and can see nearby bots and real players as `Player`.
- Controller: `python -m dayz_ai_puppet.bots` (systemd `dayz-ai-bots.service`, enabled). It hot-reloads
  `bots/manifest.json` every 5s to start/stop bot worker threads. Each worker runs its own `ServerBridge`,
  `SurvivalPolicy`, `WaypointDirector` (spread rank offset so bots pick different towns), async
  `LivePlanner` persona (`Ember`, `Breeze`, `Hawk`, `Sage`, `Flint`, `Wren`, `Cove`, `Pike`), and social
  reply loop with per-message cooldowns and directed replies.
- Bot speech uses a shared text conversation feed (`bots/social.jsonl`), not DayZ VOIP (server-side bots
  have no client microphone/PTT). Nearby bots greet each other and reply to each other in context.

Bot admin HTTP API on `127.0.0.1:8766` (`BOTS_ADMIN_PORT`):
- `GET /status` or `/bots`: per-bot health, blood, energy, position, inventory, kills, nearby targets,
  current mode, last line, and recent social feed entries.
- `POST /speak` with `{"bot": "Ember", "text": "..."}`: post a line for a bot (by name or id) into the feed.

## Batched Multi-Bot Bridge and LLM Pool (scaled 60-100 architecture)

The server-side bot system now uses a batched bridge for 10 to 100+ bots (one loop instead of per-bot file
timers):
- Server `AIServerBots` runs four timers total for all bots: config hot-reload every 10s, batch command
  read every 1.0s, physics/movement step every 0.25s for all bots (`MoveAllBots`), and batch state export
  every 2.5s. Bots themselves have no individual timers.
- State file `$profile:DayZAIPuppet/bots/bots_state.json` uses flat parallel primitive arrays (`ids`,
  `names`, `connected`, `health`, `blood`, `energy`, `water`, `posX/posY/posZ`, `moveRemaining`,
  `zombiesKilled`, `lastSeq`, `nearbyTargets` pipe-joined strings, `nearbyItems` pipe-joined strings,
  `inventory` comma-joined, `moveTicks`, `serverTimeMs`) so Enforce JSON serialization is reliable.
- Command file `bots/bots_cmd.json` is written atomically by Python (`os.replace` via `.tmp` rename)
  with flat parallel arrays. Commands stay in Python's pending map until acknowledged via `lastSeq` in
  state export (at-least-once delivery, idempotent on `m_LastCommandSeq`).
- Shared 50m grid-cell spatial cache (`4s` TTL) calls `GetObjectsAtPosition` once per cell and reuses the
  result list for nearby targets and items for all bots in that cell, instead of two scans per bot.
- Controller `python -m dayz_ai_puppet.bots` runs ONE loop (default 1s, `BOTS_LOOP_S`) reading the batch
  state once, running pure-Python `SurvivalPolicy` per bot (LLM calls on a bounded shared thread pool),
  and writing one batch command file. No 100-thread file poller.
- Multi-pool LLM routing: `LivePlanner` supports `PLANNER_EXTRA_BASE_URLS` (comma-separated, e.g. Spark
  vLLM `http://192.168.2.4:8320/v1` alongside Mac Studio `http://192.168.2.9:8331/v1`) with round-robin
  rotation, per-request failover, auto model id detection per endpoint (`/v1/models`), per-request
  timeout (`BOTS_LLM_TIMEOUT_S`, default 25s), and per-endpoint `calls/ok/fail/avg_ms` stats exposed in
  `GET :8766/status` under `llm_pool`.
- Simulation speed telemetry: `moveTicks` and `serverTimeMs` in batch state give real `sim_rate`
  (`server_ms / wall_ms`, 1.0 = full real-time) and `server_move_ticks_per_s` (nominal 4.0/s) in
  `/status` and appended every 5s to `$profile:DayZAIPuppet/bots/metrics.jsonl` for load tests.
- Zone-local social feed: bots only hear/reply to feed messages within 90m of their position, with a
  token bucket (`BOTS_SOCIAL_RATE_PER_S`, default 1.2/s, burst 2) and inflight cap
  (`BOTS_SOCIAL_MAX_INFLIGHT`, default 6). Directed replies bypass token bucket (still concurrency capped).
- Multi-cluster spawns in `bots.json`: optional `originXs` and `originZs` float arrays (town centers).
  Bots spawn in groups of 4 per cluster (`cluster = (i // 4) % len(originXs)`) with golden-angle offsets
  inside `spreadMeters` so groups share a town and social radius while spreading across the map.

## Measured staged load-test results (this host, Chernarus, native DayZServer)

Measured with `tools/bot_load_test.py` against the batched bridge. Bots spawned in groups of 4 across
8 town clusters via `originXs`/`originZs`. Each stage ran a 25s warmup plus 180s of measured samples
every 5s. Frost (a real Proton client) stayed connected throughout.

| Target bots | Mean sim rate | Mean move ticks/s | Bots moving >20m | Median bot path | Social lines | Frost uptime |
|---|---|---|---|---|---|---|
| 10 | 1.0524 | 4.21 | 8/10 (fixed by clear-box/unstick below) | 204.5m | 56 (53 directed) | 100% |
| 25 | 1.0524 | 4.21 | 23/25 | 242.2m | 74 (67 directed) | 100% |
| 50 (pre-unstick, 180s) | 1.0524 | 4.21 | 48/50 | 235.0m | 124 (102 directed) | 100% |
| 50 (post-unstick, 75s) | 0.9475 | 3.68 | 48/50 | 115.1m | 60 (36 directed) | 100% |
| 100 (post-unstick, 150s) | 1.0197 (min 0.92) | 4.02 | 100/100 | 262.1m | 108 (61 directed) | 100% |

100-bot stage detail: 30/30 clean samples over 150s after 25s warmup with no restarts. Command bridge
`pending_unacked_end` was 7 of 100 bots. LLM circuit breaker kept traffic primarily on Spark vLLM (245
ok responses, 0 failures, mean ok latency ~4.7s in window) while Mac pool was briefly circuit-opened
during contention periods (`circuit_open_s` in `/status`).

Findings from that run:
- `maxPlayers = 10` on server while 10, 25, and 50 server bots were alive and Frost stayed connected 100%
  of samples: NULL-identity `PlayerBase` bots do not consume `maxPlayers` client slots on this build.
- Batched bridge (one command read/s, one state write/2.5s, 50m shared spatial cache) kept `sim_rate`
  flat at ~1.05 from 10 to 50 bots in the 180s runs and mean 1.02 at 100 bots (brief dips to ~0.92).
- Dual LLM pools: Spark vLLM (`192.168.2.4:8320`) handled 179/182 calls with 0 hard failures (~3.1s mean
  ok latency at 50 bots). Mac pool (`192.168.2.9:8331`) saw ~20% timeouts under concurrent load (~8.1s
  avg ok latency), and per-request failover kept bot responses flowing. Added per-endpoint circuit
  breaker: 2 consecutive failures opens that endpoint for 45s (auto half-open fallback if all open),
  exposed as `circuit_open_s` in `/status` `llm_pool`.
- Stuck bots: clear-box spawn placement plus a server-side `CheckBotStuckEscape()` every 3.5s (if a bot
  wants to move but moved <0.5m it moves to a nearby clear box 4-10m away) resolves bots spawning inside
  fences/crates.

Run your own staged test:
```bash
.venv/bin/python tools/bot_load_test.py --stages 10,25,50 --duration 180 --warmup 25 --leave-count 12
```

## Negotiated Friendships, Truces, Trades, and Alliances

Server-side bots now form persistent, behavior-changing relationships instead of only chatting:

- Identity-tagged perception: `nearby_targets` player entries are tagged (`"Player:bot2 (14m NE)"`,
  `"Player:Frost (20m W)"`, `"Player:human_<steamId> (..)"`) so bots know *which* survivor is nearby.
- Per-bot persistent relationship book: `$profile:DayZAIPuppet/bots/<botId>/relationships.json` stores
  trust score (-100..100), encounter count, recent conversation turns (both sides' lines), active pact
  type and expiry, executed trade history, and pending offers. Pacts persist across controller restarts.
- Deterministic handshake protocol with LLM-generated speech:
  - Bots propose alliances, non-aggression truces, or trades when trust and inventory thresholds pass.
  - Receiver evaluates against its own trust rules (`alliance` needs trust >= 18 for bot proposals, >= 10
    for human requests). Accepted proposals form the pact on the receiver immediately and send a
    structured `ack_type` back so the proposer forms the matching pact symmetrically. Terminal
    acknowledgements are tagged `kind: "ack_note"` and not re-answered, so handshakes always terminate.
  - Starter cargo (bandages, pears, apples, soda, knife) is created via `CreateObject` and transferred
    with `TakeEntityToTargetInventory`/`ServerTakeEntityToHands` because direct `CreateInInventory`
    drops items on fresh server-spawned `PlayerBase` entities). Trades use a dedicated `drop_trade_gift`
    bridge action that physically places a supply item on the ground once per trade (tracked in
    `executed_trades`): drops a real owned item when present, or places a whitelisted supply parcel
    (`Pear`, `SodaCan_Cola`, `BandageDressing`, etc.) on the ground in front of the bot when simulated
    cargo is empty (`placed trade gift on ground: <item>`). Human trade proposals fall back to a
    sensible parcel class (food, cola for water, bandage for meds) so trades never fail on empty cargo.
  - The LLM only writes the natural spoken line matching the already-decided outcome and receives trust
    score, active pact, and the last 6 turns of conversation history as context.
- Pacts bind movement policy: bots with an active `alliance` pact follow and regroup near their partner
  (override travel moves toward partner when >16m away, suppressing far LLM travel pulls while still
  honoring heal/eat/drink and close-zombie survival reflexes). Alliances last 10 minutes, truces 10
  minutes, trade pacts 5 minutes and auto-expire.
- Human-to-bot negotiation channels:
  - In-game text chat: `MissionServer.OnEvent` hooks `ChatMessageEventTypeID` into `$profile:DayZAIPuppet/human_inbox.json`
    and `BotSupervisor` ingests new lines into `SocialFeed` with speaker position.
  - Bot-to-human game voice: direct bot replies to a human (`to_id` human tag) are spoken **over real
    DayZ VOIP** via the voice-relay bridge (`BOTS_VOICE_RELAY=true` by default, posting to
    `BOTS_VOICE_RELAY_URL`, default `http://127.0.0.1:8765/speak`: Piper TTS -> virtual mic -> PTT).
    An echo guard records relayed texts and excludes them from the Frost voice bridge so bots never
    hear their own VOIP lines back. Ambient bot-to-bot chatter is not spoken over VOIP. In parallel,
    bot lines are written to `bots/chat_out.json` with per-bot sequence acks (`chatSeqs`) and delivered
    via `hp.MessageStatus` on the server. Verified limitation on this native Linux server build:
    `ChatMP`/`MessageStatus` advance server-side sequence acks without rendering text in the client's
    HUD chat/banner widget, which is why the VOIP voice relay is the primary audible human channel.
  - Frost voice bridge: nearby bots ingest new Frost `voice_history.jsonl` `heard`/`spoken` entries
    tagged with Frost's live position, so bots within 90m hear what Frost says on VOIP.
  - HTTP simulation endpoint: `POST http://127.0.0.1:8766/human_say` with
    `{"text": "Ember, let's form an alliance!", "from": "Drew", "to_bot": "Ember"}` (optional `id`, `x`, `z`).
- `GET :8766/status` includes per-bot `relationships` (trust, pact, seconds left, trade item) and
  `active_alliance` label, plus `ally_follow:<name>` modes showing pact movement live.

Bot name targeting in human chat: mentioning a bot by name (fuzzy-tolerant for typos from low-FPS typing
or Whisper STT, e.g. `"Eberm ..."` still routes to `Ember`) routes a broadcast or chat message directly to
that bot even if it is far away; bots reply directly to the sender's `human_<steamId>` tag via status HUD
banner delivery. Also `MissionServer.OnEvent` chat hook uses `ChatMessageEventTypeID` and writes
`human_inbox.json` for the Python supervisor to ingest.
## AI agent self-model and survival-first directive

Every bot prompt is anchored by `AI_AGENT_CORE_DIRECTIVE` (`bots/directive.py`), which explains:
- It is an AI agent playing DayZ (Chernarus) controlling a survivor via the server bridge.
- Primary objective: keep the character alive for as long as possible and learn to play DayZ better
  over time (vitals, water, bleeding, terrain, looting survival gear, avoiding losing fights).
- Secondary objectives: alliances, trade, exploration, or combat styles are allowed when they serve
  survival or when deliberately chosen, never blindly overriding self-preservation. Humans and bots
  can help or betray; judge by verified deeds over time.
- Learning directive: read `last_action_result`, avoid repeating failed moves/loots, and the prompt
  receives `alive_s` (seconds survived in this life) so the model sees its current run length.

Lifetime tracking (`LifeTracker` in `bots/directive.py`): records life start/end/duration to
`bots/life_history.jsonl` once per death (no duplicates), persists active lives in
`bots/active_lives.json` across controller restarts, and exposes `survival_stats`
(`mean_lifetime_recent_s`, `max_lifetime_recent_s`, `completed_lives_total`) plus per-bot `alive_s` in
`GET :8766/status`.
