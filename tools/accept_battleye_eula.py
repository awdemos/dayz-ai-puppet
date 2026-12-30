#!/usr/bin/env python3
"""Proactively auto-accept BattlEye EULA and privacy consent for DayZ Proton prefixes.

Idempotent and safe to run before every DayZ client launch. Supports Flatpak Steam,
native Steam, and explicit --prefix paths.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _update_kv_lines(text: str, updates: dict[str, str], section: str | None = None) -> str:
    """Update key=value pairs while preserving unrelated lines and sections."""
    lines = text.splitlines()
    out: list[str] = []
    remaining = dict(updates)
    in_section = section is None
    section_inserted = False

    def flush_section() -> None:
        nonlocal section_inserted
        if not section_inserted:
            for k in sorted(remaining):
                out.append(f"{k}={remaining[k]}")
            remaining.clear()
            section_inserted = True

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_section and section is not None and not section_inserted:
                flush_section()
            in_section = (section is None or stripped[1:-1].lower() == section.lower())
            if section is None:
                in_section = True
            out.append(line)
            continue
        if in_section and "=" in stripped and not stripped.startswith(("#", ";")):
            k = stripped.split("=", 1)[0].strip()
            if k in remaining:
                out.append(f"{k}={remaining.pop(k)}")
                continue
        out.append(line)

    if section is None:
        if remaining:
            for k in sorted(remaining):
                out.append(f"{k}={remaining[k]}")
        return "\n".join(out) + "\n"

    if not section_inserted and in_section:
        flush_section()
    if not section_inserted:
        if out and out[-1].strip() != "":
            out.append("")
        out.append(f"[{section}]")
        for k in sorted(remaining):
            out.append(f"{k}={remaining[k]}")
    return "\n".join(out) + "\n"


def apply_eula_acceptance(prefix: Path, game_dir: Path) -> dict[str, object]:
    """Write BattlEye consent artifacts inside one Proton prefix."""
    written: list[str] = []
    users_root = prefix / "drive_c" / "users"
    all_dirs = sorted(p for p in users_root.iterdir() if p.is_dir()) if users_root.is_dir() else []
    user_dirs = list(all_dirs)
    skip = ("All Users", "Default", "Default User", "Public")
    user_dirs = [d for d in user_dirs if d.name not in skip]
    if not user_dirs:
        default_user = users_root / "steamuser"
        user_dirs = [default_user]

    for user_dir in user_dirs:
        be_local = user_dir / "AppData" / "Local" / "BattlEye"
        (be_local / "EULA").mkdir(parents=True, exist_ok=True)
        (be_local / "Privacy").mkdir(parents=True, exist_ok=True)

        consent_file = be_local / "dayz"
        old_consent = consent_file.read_text(encoding="utf-8") if consent_file.exists() else ""
        new_consent = _update_kv_lines(old_consent, {"UserConsentReceived": "1"})
        consent_file.write_text(new_consent, encoding="utf-8")
        written.append(str(consent_file))

        privacy_file = be_local / "Privacy" / "dayz"
        old_priv = privacy_file.read_text(encoding="utf-8") if privacy_file.exists() else ""
        new_priv = _update_kv_lines(old_priv, {"DoNotAsk": "1"})
        privacy_file.write_text(new_priv, encoding="utf-8")
        written.append(str(privacy_file))

        eula_src = game_dir / "BattlEye" / "EULA" / "en.txt"
        if eula_src.exists():
            for lang in ("en-US", "en"):
                dst = be_local / "EULA" / f"dayz-{lang}.txt"
                dst.write_bytes(eula_src.read_bytes())
                written.append(str(dst))

    be_ini = game_dir / "BattlEye" / "BELauncher.ini"
    if be_ini.exists():
        old_ini = be_ini.read_text(encoding="utf-8", errors="replace")
        new_ini = _update_kv_lines(old_ini, {"PrivacyBox": "2"}, section="Launcher")
        if new_ini != old_ini:
            be_ini.write_text(new_ini, encoding="utf-8")
            written.append(str(be_ini))

    return {"prefix": str(prefix), "files_updated": len(written), "paths": written}


def discover(
    prefixes: list[str] | None = None, steam_roots: list[str] | None = None
) -> tuple[list[Path], list[Path]]:
    """Find (prefixes, game_dirs) for DayZ appid 221100 across Steam installations."""
    home = Path.home()
    roots = [Path(r) for r in (steam_roots or [])] or [
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        home / ".local/share/Steam",
        Path("/var/home/a/.var/app/com.valvesoftware.Steam/.local/share/Steam"),
        Path("/var/home/a/.local/share/Steam"),
    ]
    found_prefixes: list[Path] = []
    found_games: list[Path] = []
    seen: set[Path] = set()

    for p in prefixes or []:
        path = Path(p)
        if path not in seen:
            found_prefixes.append(path)
            seen.add(path)

    for root in roots:
        game = root / "steamapps" / "common" / "DayZ"
        if game.is_dir() and game not in found_games:
            found_games.append(game)
        auto_pfx = root / "steamapps" / "compatdata" / "221100" / "pfx"
        if auto_pfx.is_dir() and auto_pfx not in found_prefixes:
            found_prefixes.append(auto_pfx)

    valid_games = found_games
    return found_prefixes, valid_games


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prefix", action="append", default=[], help="Proton pfx directory (repeatable)"
    )
    parser.add_argument("--steam-root", action="append", default=[], help="Steam root directory")
    parser.add_argument("--game-dir", default="", help="Explicit DayZ game directory for EULA text")
    parser.add_argument("--json", action="store_true", help="Print JSON result")
    args = parser.parse_args()

    prefixes, games = discover(args.prefix or None, args.steam_root or None)
    if args.game_dir:
        games = [Path(args.game_dir)] + games
    game_dir = games[0] if games else Path(".")

    results = [apply_eula_acceptance(p, game_dir) for p in prefixes]
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for r in results:
            print(f"BattlEye EULA auto-accepted for {r['prefix']} ({r['files_updated']} files)")


if __name__ == "__main__":
    main()
