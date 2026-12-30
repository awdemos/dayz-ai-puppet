# AGENTS.md — dayz-ai-puppet

Agent session entry point for the DayZ AI Puppet controller.

## Start here

1. Read `README.md` for architecture, setup, and the full config table.
2. Review `pyproject.toml` for dependencies and tool configuration.
3. Look at `src/dayz_ai_puppet/` module layout below before editing code.
4. Never commit `.env` files — secrets (`KIMI_API_KEY`) stay local.

## Project layout

```
src/dayz_ai_puppet/
  __main__.py          CLI entry point (signal handling, arg parsing)
  config.py            pydantic-settings environment config
  loop.py              Main see-think-act loop
  curriculum.py        Curriculum goal engine (progress counters, auto-advance, terminal stop)
  live/                Continuous Linux live runtime (`python -m dayz_ai_puppet.live`): supervisor, policy, bridge, planner, voice, dialogue, admin HTTP
  bots/                Multi-bot runtime (`python -m dayz_ai_puppet.bots`, `dayz-ai-bots.service`, port 8766) driving server-side bots via per-bot bridge files
  agent/
    actions.py         Action dataclasses and JSON parsing
    kimi.py            Kimi 2.6 Vision API client (OpenAI SDK)
    prompts.py         System prompt construction + state formatting
  input/
    controller.py      Keyboard/mouse injection via pydirectinput, uinput, or X11
  memory/
    experience.py      JSON persistence for deaths/successes
    vector_store.py    Proximity + feature similarity search
  navigation/
    gps.py             Chernarus landmarks, bearing/distance
  reflexes/
    combat.py          Hardcoded combat reflexes (prone/melee/heal)
  server/
    state_client.py    HTTP/file polling for DayZ server state
  vision/
    capture.py         XGetImage window capture (mss fallback) + resize/base64 JPEG
server-mod/@DayZAIPuppet/   DayZ Enforce Script mod (not tested in CI)
```

## Development commands

```bash
# Setup (Python 3.11+, uv recommended)
uv venv
source .venv/bin/activate   # or .venv\Scripts\activate on Windows
uv pip install -e ".[dev]"

# Run the controller (requires DayZ + Windows for input injection)
python -m dayz_ai_puppet

# Run tests
python -m pytest tests/ -q

# Lint/format
ruff check src tests
ruff format src tests
```

## Key conventions

- `pydantic-settings` loads config from `.env`; copy `.env.example` to `.env` and set `KIMI_API_KEY`.
- Input backend `auto` uses pydirectinput when importable (Windows), `/dev/uinput` on Linux when writable, and X11 XTEST otherwise (`INPUT_BACKEND=uinput` or `x11` to force). Prefer `uinput` on Wayland/Proton because XTEST key events are not delivered there; uinput keys, buttons, and relative mouse motion reach the game directly. Window focus/capture targets `WINDOW_NAME` via xdotool (excluding launcher windows), and capture uses `XGetImage` on the window because root `mss` grabs can be black on XWayland.
- Screenshots are resized to `CAPTURE_WIDTH x CAPTURE_HEIGHT` and JPEG-encoded before being sent to the Vision API.
- The server mod writes `$profile:DayZAIPuppet/state.json` continuously; the controller reads it via `SERVER_STATE_FILE` (set `SERVER_STATE_URL=""` for direct file reads).
- Server command bridge: when `SERVER_COMMAND_FILE` points to `$profile:DayZAIPuppet/command.json`, `move`, `look`, `run`, and `stop` actions write 32-bit-safe incrementing `seq` commands that the server mod applies directly to the bound player (`SetPosition`/`SetDirection` on a 0.25s timer). Non-bridge actions do not emit OS keystrokes in bridge mode. Keep `seq` below 2^31 because Enforce `int` is 32-bit.
- Agent goal and prompt: set `AGENT_GOAL` and `AGENT_EXTRA_PROMPT`, or point `AGENT_GOAL_FILE` at a JSON file `{"goal": "...", "prompt": "..."}` (or plain-text goal) for live hot-reload on every tick. In bridge mode the LLM's own `move`/`look`/`run`/`stop` decisions are executed (look `yaw` is in degrees). Set `NAV_TARGET_NAME` (for example `Tisy Military Base`) to add target bearing, distance, and heading error telemetry to prompts.
- Text planner: setting `PLANNER_BASE_URL` (for example Mac Studio `http://192.168.2.9:8331/v1` with `ThinkingCap-Qwen4-35B-A3B-Q4_K_M`) uses a text-only planner on ticks without a screenshot (telemetry from `state.json`, thinking disabled via `chat_template_kwargs.enable_thinking=false`). `VISION_EVERY_N_TICKS=0` uses Mac Studio on every tick; set `>0` to run cloud vision every Nth tick.
- Reflexes run before the LLM call: prone when shot, melee infected within `REFLEX_MELEE_RANGE`, heal below `REFLEX_LOW_HEALTH_THRESHOLD`.
- Curriculum mode: set `CURRICULUM_ENABLED=true` with optional `CURRICULUM_FILE` (JSON list or `{"stages": [...]}`). Stages have `id`, `kind` (`equip_weapon`, `kill_zombies`, `reach_point`, `vitals_min`, `survive_time`), `goal`, `prompt`, and kind fields (`target_count` + `spawn_zombie` for kill stages, `x`/`z`/`radius` for checkpoints, `min_water`/`min_energy`, `duration_s`). Engine baselines `zombies_killed` per stage, emits `spawn_zombie` with a 20s cooldown when needed, sidesteps after repeated water/steep `blocked` results, records `record_success("curriculum", ...)` lessons on stage completion, skips LLM calls on command-only ticks, and sends `stop` plus exits cleanly when all stages complete if `CURRICULUM_STOP_ON_COMPLETE=true`. `SERVER_STATE_MAX_AGE_S` (default 15) treats stale `state.json` files as disconnected. Dead puppets (`health <= 0`) never call the LLM and only record death once per death.

## Gotchas

- `ModuleNotFoundError: No module named 'dayz_ai_puppet'` means the editable install wasn't run (`uv pip install -e ".[dev]"`).
- `RuntimeError: pydirectinput requires Windows` is expected on non-Windows development machines.
- Input injection goes to the currently focused window — DayZ must be focused.
- Server mod `AIMission` binds `state.json` to the connected puppet player (`OnClientReadyEvent`) by default (`spawnStandalone: false` in `$profile:DayZAIPuppet/config.json`); set `spawnStandalone: true` only for server-only standalone testing.

## Live runtime notes

- Production continuous mode on this host is `python -m dayz_ai_puppet.live` via `dayz-ai-puppet.service` (not `python -m dayz_ai_puppet`).
- Depends on `xvfb-99.service` (Fedora native Xvfb at `/var/home/a/.local/opt/xvfb/usr/bin/Xvfb` with GLX on `:99`), `steam-flatpak.service` (`DISPLAY=:99`, `--filesystem=/tmp/.X11-unix`), and `dayz-ai-server.service`.
- PBO rebuild after editing `server-mod/`: `python3 /var/home/a/dayz-server/tools/pack_pbo.py server-mod/@DayZAIPuppet/Addons/DayZAIPuppet /tmp/DayZAIPuppet.pbo DayZAIPuppet` then copy to DayZServer `@DayZAIPuppet/Addons/DayZAIPuppet.pbo` and restart `dayz-ai-server.service`.
- Voice uses XTEST PTT `o` (`kO` in `UAVoiceOverNet`), PipeWire `dayz_ai_voice_sink` + remap source `dayz_ai_voice_src`, Piper persistent worker, and `/usr/bin/python3` Whisper persistent worker. Keep loops non-blocking; never run Whisper synchronously in the gameplay tick.

## Quality gates

Run before committing:

```bash
ruff check src tests
python -m pytest tests/ -q
```

## CI policy

Never use GitHub Actions in this project. Do not create or commit `.github/workflows/` files, ever. If automation is needed, run it locally.
