"""Configuration loaded from environment variables and .env file."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configurable parameters for the DayZ AI Puppet controller.

    Values are loaded from environment variables or a .env file in the
    project root. See .env.example for documentation of each variable.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Kimi API ──────────────────────────────────────────────────────
    kimi_api_key: str = ""
    kimi_base_url: str = "https://api.moonshot.ai/v1"
    kimi_model: str = "kimi-k2.6"
    kimi_temperature: float | None = None
    kimi_max_tokens: int = 1536
    kimi_token_file: str = ""

    # Input and window target (Linux X11/XWayland)
    input_backend: str = "auto"  # auto, uinput, pydirectinput, x11
    x_display: str = ""  # empty uses DISPLAY environment variable
    window_name: str = "DayZ"

    # ── AI Controller ─────────────────────────────────────────────────
    tick_rate: float = 2.0  # seconds between decision cycles
    log_level: str = "INFO"

    # ── Screen Capture ────────────────────────────────────────────────
    capture_width: int = 1280
    capture_height: int = 720
    capture_monitor: int = 1  # 1-based; 1 = primary monitor
    capture_quality: int = 85  # JPEG quality 1-100

    # ── Server State Bridge ───────────────────────────────────────────
    server_state_url: str = "http://localhost:8080/ai-state"
    server_state_file: str = ""  # fallback: absolute path to state JSON
    server_state_timeout: float = 5.0
    server_command_file: str = ""  # if set, server mod command bridge drives move/look/stop

    # Text planner (e.g. Mac Studio local llama.cpp pool); used on ticks without screenshot
    planner_base_url: str = ""
    planner_api_key: str = "none"
    planner_model: str = "ThinkingCap-Qwen4-35B-A3B-Q4_K_M"
    planner_max_tokens: int = 256
    # Vision: every N live ticks, capture the game window and ask the vision
    # model for a scene description. 0 = disabled (text planner only).
    # Default endpoint is the local DGX Spark vLLM (vision-capable NVFP4
    # build of the same planner model); the Mac Studio llama.cpp pool is
    # text-only. Local models only -- no paid APIs.
    vision_every_n_ticks: int = 6
    vision_base_url: str = "http://192.168.2.4:8320/v1"
    vision_model: str = "ThinkingCap-Qwen4-35B-A3B-NVFP4"
    vision_api_key: str = "none"
    vision_max_tokens: int = 400
    nav_target_name: str = ""
    nav_target_x: float = 0.0
    nav_target_z: float = 0.0
    agent_goal: str = ""
    agent_extra_prompt: str = ""
    agent_goal_file: str = ""
    bridge_coach_enabled: bool = True
    decision_log_file: str = ""
    curriculum_enabled: bool = False
    curriculum_file: str = ""
    curriculum_stop_on_complete: bool = True
    server_state_max_age_s: float = 15.0
    live_tick_s: float = 1.5
    planner_min_interval_s: float = 5.0
    planner_extra_base_urls: str = ""
    voice_enabled: bool = True
    voice_ptt_code: int = 24
    voice_ptt_key: str = "o"
    voice_input_mode: str = "xtest"
    voice_sink_name: str = "dayz_ai_voice_sink"
    voice_source_name: str = "dayz_ai_voice_src"
    voice_tts_python: str = "/var/home/a/.tmp/opencode/piper-venv/bin/python"
    voice_tts_model: str = (
        "/var/home/a/.cache/meridian-tts-voices/en_US-norman-medium.onnx"
    )
    voice_stt_python: str = "/usr/bin/python3"
    voice_whisper_model: str = "tiny"
    voice_cooldown_s: float = 5.0
    live_status_file: str = "data/live_status.json"
    admin_port: int = 8765
    bots_admin_port: int = 8766
    bots_base_dir: str = "/var/home/a/dayz-server/profiles/DayZAIPuppet/bots"
    bots_manifest_file: str = (
        "/var/home/a/dayz-server/profiles/DayZAIPuppet/bots/manifest.json"
    )
    bots_exclude_file: str = (
        "/var/home/a/dayz-server/profiles/DayZAIPuppet/bots/exclude.json"
    )
    bots_social_cooldown_s: float = 28.0
    bots_llm_min_interval_s: float = 12.0
    bots_llm_workers: int = 12
    bots_social_rate_per_s: float = 1.2
    bots_social_max_inflight: int = 6
    bots_llm_timeout_s: float = 25.0
    bots_loop_s: float = 1.0
    bots_voice_relay: bool = True
    bots_voice_relay_url: str = "http://127.0.0.1:8765/speak"

    # ── Memory & Learning ─────────────────────────────────────────────
    memory_path: str = "data/experience_memory.json"
    max_short_term_memory: int = 20

    # ── Reflexes ──────────────────────────────────────────────────────
    reflex_enabled: bool = True
    reflex_melee_range: float = 3.0  # metres
    reflex_low_health_threshold: float = 0.3  # fraction of max health

    # ── Navigation ────────────────────────────────────────────────────
    landmark_db_path: str = "data/landmarks.json"
