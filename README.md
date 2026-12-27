# DayZ AI Puppet

<!-- product-intro-video -->
<a href="https://github.com/awdemos/dayz-ai-puppet/releases/download/intro-video/awdemos-dayz-ai-puppet-intro.mp4"><img src="https://github.com/awdemos/dayz-ai-puppet/releases/download/intro-video/awdemos-dayz-ai-puppet-preview.gif" alt="DayZ AI Puppet intro video preview (click for full video with sound)" width="100%"></a>

<p align="center"><a href="https://github.com/awdemos/dayz-ai-puppet/releases/download/intro-video/awdemos-dayz-ai-puppet-intro.mp4">Watch or download the intro video with sound (MP4)</a> | <a href="https://github.com/awdemos/dayz-ai-puppet/releases/download/intro-video/awdemos-dayz-ai-puppet-poster.jpg">Poster image</a></p>
<!-- /product-intro-video -->


An experimental Python agent that plays DayZ. It captures the game window, sends the screenshot plus game state to the Kimi 2.6 Vision model, and injects keyboard and mouse input based on the JSON the model returns.

## What it does

Three pieces fit together:

1. **AI controller (Python)** - captures screenshots, sends them to the Kimi 2.6 Vision API, parses the JSON actions that come back, and injects keyboard and mouse input into the DayZ client window.
2. **DayZ server mod (Enforce Script, DayZ's modding language)** - spawns and tracks an AI player entity on the server and exports game state (health, inventory, position, nearby entities) to a JSON file.
3. **Kimi 2.6 Vision API** - a multimodal large language model (LLM) that receives the screenshot and a text description of game state and returns survival decisions as JSON.

The controller runs a see-think-act loop: capture, read state, decide, act, repeat.

### Decision hierarchy

- **Reflexes** - hardcoded reactions that fire without a model call: go prone (lie down) when shot, melee when an infected (DayZ's zombie enemies) is close, heal when health is low.
- **LLM strategy** - everything else goes to the model: movement, looting, navigation, combat tactics.
- **Experience memory** - deaths and successes are recorded and looked up later, so similar past situations can be included in a prompt. This is retrieval augmented generation (RAG): find records that resemble the current situation, then paste them into the prompt.

## Project status

This is untested, experimental code. It has not been validated against a running DayZ instance. The repository includes unit tests for the Python modules with mocked I/O, but no integration or end-to-end testing has been performed, and the server mod has not been compiled or tested in game.

Use at your own risk. Expect bugs, missing edge cases, and API incompatibilities.

## Requirements

| Requirement | Why |
|-------------|-----|
| Python 3.11 or newer | Runs the AI controller |
| Windows | `pydirectinput`, the input injection library, only works on Windows |
| [uv](https://docs.astral.sh/uv/) or pip | Package installation |
| DayZ (Steam) | The game the agent plays |
| DayZ server | Hosts the `@DayZAIPuppet` mod |
| Kimi API key | Access to the Kimi 2.6 Vision model at [platform.moonshot.cn](https://platform.moonshot.cn) |

You can develop and run the tests on Linux or macOS. Input injection into a DayZ client needs Windows.

## Install

```bash
git clone https://github.com/awdemos/dayz-ai-puppet.git
cd dayz-ai-puppet

# with uv
uv venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Linux/macOS, dev and tests only
uv pip install -e ".[dev]"

# or with pip
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

Check the install and run the tests:

```bash
python -c "import dayz_ai_puppet; print('OK')"
python -m pytest tests/ -v
```

## Configure

```bash
cp .env.example .env
```

Open `.env` and set your Kimi API key. `.env.example` lists every setting the controller reads along with its default, so treat that file as the reference for configuration rather than anything written here. The API is billed per use by the provider; check their pricing page.

The controller talks to Kimi through the standard `openai` Python SDK, since the API is OpenAI compatible.

## Server mod

The mod runs on the DayZ server, not on the machine running the controller. It spawns an AI player and writes that player's state to a JSON file the controller reads.

1. Copy `server-mod/@DayZAIPuppet/` into your DayZ server's mod directory, alongside your other `@ModName` folders.
2. Add it to the server startup parameters:
   ```
   -mod=@DayZAIPuppet
   ```
   With other mods already present: `-mod=@OtherMod;@DayZAIPuppet`
3. Restart the server.

The repository ships the mod as sources only: `config.cpp` plus Enforce Script files under `Addons/DayZAIPuppet/scripts/`. No build or packing steps are documented in this repo, so whether DayZ will load the folder as-is or whether you need to pack it into a pbo first is something you have to work out with DayZ modding tooling.

## Connecting controller to server state

The controller reads the state file the mod produces.

- **Same machine:** point the state file setting in `.env` at the `state.json` the mod writes.
- **Different machines:** make the file reachable over a network share or a sync tool, then point the setting at the local path.

`.env.example` also exposes an HTTP state endpoint setting. Nothing in this repository serves that endpoint, so the file path is the option that works with what is here.

## Run

Start DayZ on the client machine, load into the server running the mod, then start the controller:

```bash
python -m dayz_ai_puppet
```

or, once the package is installed, the console script it declares:

```bash
dayz-ai-puppet
```

Each cycle captures a screenshot, reads the AI player's state, checks the hardcoded reflexes, asks the model for a decision, and executes the returned actions. Stop it with `Ctrl+C`.

Run `python -m dayz_ai_puppet --help` for the arguments this build actually accepts.

## Module reference

| Module | Description |
|--------|-------------|
| `config.py` | Settings loaded from environment variables and `.env` via pydantic-settings |
| `vision/capture.py` | Screen capture with mss, resize, base64 JPEG encoding |
| `input/controller.py` | Keyboard and mouse injection via pydirectinput |
| `agent/kimi.py` | Kimi Vision API client built on the OpenAI SDK |
| `agent/actions.py` | Action types, JSON parsing, parameter validation |
| `agent/prompts.py` | System prompt construction and game state formatting |
| `memory/experience.py` | Death and success recording with JSON persistence |
| `memory/vector_store.py` | Similarity search over past experience |
| `navigation/gps.py` | Chernarus (the game's default map) landmark data, bearing and distance math |
| `reflexes/combat.py` | Hardcoded combat reflexes: prone, melee, heal |
| `server/state_client.py` | Game state polling from file or HTTP |
| `loop.py` | The see-think-act loop |
| `__main__.py` | CLI entry point |

## License

MIT
