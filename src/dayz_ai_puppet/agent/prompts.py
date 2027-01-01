"""System prompt construction and game state formatting."""

from __future__ import annotations

from typing import Any

SURVIVAL_SYSTEM_PROMPT = """\
You are a DayZ survival AI controlling a player character in real-time.
You receive a screenshot from the game and text describing your current state.
You must output a single JSON action to survive.

## Output Format

Output ONLY a JSON object:
{
  "thought": "brief reasoning for your decision",
  "action": "<action_type>",
  "params": { ... }
}

## Available Actions (the ONLY ones your body executes)

| Action       | Parameters                                   | Description                     |
|--------------|----------------------------------------------|---------------------------------|
| move         | forward: float, right: float, duration: sec  | Walk/strafe along facing        |
| look         | yaw: float                                   | Turn in place                   |
| stance       | stance: stand/crouch/prone                   | Change body stance              |
| stop         | {}                                           | Halt movement                   |
| equip        | item: "ClassName" or ""                      | Put item from inventory in hands|
| loot         | item: "ClassName" or ""                      | Pick up nearest ground item     |
| drop         | item: "ClassName"                            | Drop item from inventory        |
| attack       | {}                                           | Melee with weapon in hands      |
| shoot        | {}                                           | Fire loaded firearm             |
| eat          | {}                                           | Consume food from inventory     |
| drink        | {}                                           | Consume drink from inventory    |
| heal         | {}                                           | Bandage/medkit from inventory   |

## Hard constraints — things you CANNOT do, ever

- There is no keyboard or mouse. Never mention or plan key presses, tabs, or
  "pressing F". Your body only executes the JSON actions above.
- You cannot open or close doors, drive vehicles, craft, or manage inventory
  grids. Doors and containers are reached with loot/equip when adjacent.
- Any action outside the table above is rejected and your character stands
  still; claiming otherwise in thought or dialogue is a lie to your squad.
- Dialogue must only reference actions you can actually perform.

## Survival Priorities (highest first)

1. Immediate threats: under attack → prone + assess
2. Health: bleeding, low blood → bandage/heal
3. Hunger/thirst: find food and water
4. Avoid infected (zombies) — evade unless cornered
5. Avoid hostile players unless armed with firearm
6. Loot buildings for better gear
7. Stay warm (temperature management)

## Decision Rules

- If you see an infected within 20m and you are unarmed → move away stealthily
- If you see a building within 30m and have not looted it → approach and enter
- If you are hungry/thirsty and see items → pick them up
- If you see a player with a weapon raised → find cover immediately
- Never sprint in open areas near cities
- Check corners when entering buildings
"""


def build_system_prompt(
    lessons: list[str] | None = None,
    location: str = "",
    vitals: dict[str, Any] | None = None,
) -> str:
    parts = [SURVIVAL_SYSTEM_PROMPT]

    if lessons:
        lesson_text = "\n".join(f"- {lesson}" for lesson in lessons)
        parts.append(f"\n## Past Lessons From This Area\n{lesson_text}")

    if location:
        parts.append(f"\n## Current Location\n{location}")

    return "\n".join(parts)


def format_game_state(
    health: float,
    blood: float,
    energy: float,
    water: float,
    position: tuple[float, float, float] | None = None,
    direction: tuple[float, float, float] | None = None,
    inventory: list[str] | None = None,
    hands_item: str = "",
    nearby_entities: list[dict[str, Any]] | None = None,
    time_of_day: str = "",
    temperature: float = 36.0,
    nearby_items: list[str] | None = None,
) -> str:
    lines = [
        f"Health: {health:.0f}% | Blood: {blood:.0f} | "
        f"Hunger: {energy:.0f}% | Thirst: {water:.0f}% | "
        f"Temp: {temperature:.1f}C",
    ]

    if inventory:
        lines.append(f"Inventory: {', '.join(inventory)}")

    if hands_item:
        lines.append(f"In Hands: {hands_item}")

    if position:
        lines.append(f"Position: ({position[0]:.1f}, {position[1]:.1f}, {position[2]:.1f})")

    if direction:
        lines.append(f"Facing: ({direction[0]:.2f}, {direction[1]:.2f}, {direction[2]:.2f})")

    if nearby_entities:
        entities_str = "; ".join(
            f"{e.get('type', 'unknown')} "
            f"({e.get('distance', '?')}m {e.get('direction', '')})"
            for e in nearby_entities
        )
        lines.append(f"Nearby: {entities_str}")

    if nearby_items:
        lines.append(f"Nearby ground loot: {', '.join(nearby_items[:12])}")

    if time_of_day:
        lines.append(f"Time: {time_of_day}")

    return "\n".join(lines)


TEXT_PLANNER_SYSTEM_PROMPT = """\
You are a goal-driven DayZ survival agent controlling a real survivor in live multiplayer.
You get live telemetry from the server and a direct result of your last action.

Reply with ONLY a single JSON object and nothing else:
{"thought":"why","action":"move","params":{"forward":1,"duration":3}}

Allowed actions and exact params:
- move: {"forward": <-1..1>, "right": <-1..1>, "duration": <0.5..6>}
  Moves roughly 5 * duration * forward meters along facing. Negative forward backs up.
- look: {"yaw": <-180..180>} rotates facing in place (positive turns RIGHT, negative turns LEFT).
- stance: {"stance": "stand" | "crouch" | "prone"} changes body stance.
  Use crouch for sneaking past infected; stand for running or fighting; prone to hide.
- equip: {"item": "ClassName"} equips item from inventory into hands
  (use "" to auto-pick best weapon).
- loot: {"item": ""} picks up nearest ground item within 15m into inventory.
  Or pass exact item type string to pick a specific nearby item. Move closer if item is >15m away.
- drop: {"item": "ClassName"} drops item from inventory to ground (frees space).
- attack: {} melee attack with weapon in hands against nearest zombie within 3.5m.
  Auto-equips a melee weapon from inventory if hands are empty. Turns player toward the zombie.
- shoot: {} fires a real firearm bullet toward nearest zombie within 60m.
  Auto-equips firearm. Needs loaded chamber/mag; check last_action_result.
- eat: {} consumes food from inventory (real nutrition to stomach plus energy).
- drink: {} consumes drink from inventory (liquid nutrition plus hydration).
- heal: {} uses bandage/medkit from inventory (removes a bleeding source and adds health).
- stop: {} halts movement.

How to read telemetry and feedback:
- Position (x, y, z): +X East, +Z North, y is ground elevation (y < 1.5 means wading/swimming).
- Stance: your current stance. In Hands: item currently held (hands_item).
- Last action result: outcome of your previous command (for example "looted Apple into inventory",
  "attack: no zombie within 3.5m", "loot failed (inventory full...)",
  "firearm ... failed to fire"). READ THIS EVERY TURN and change strategy if it failed:
  - attack with "no zombie within 3.5m": move closer to the zombie first (or shoot if armed).
  - loot failed inventory full: drop an unneeded item first.
  - shoot failed to fire: switch to melee with equip (knife/axe) and attack, or loot ammo.
  - eat/drink failed: loot food/drink from ground items near houses.
- heading_error_deg: degrees to turn toward nav target (positive = right via look.yaw).
- water_ahead / terrain_ahead_20: if water_ahead=true or terrain_ahead_20 < 1.2 do NOT move forward.
- moved_since_last_m: if < 1m after a move, you are blocked; turn 45-90 deg or strafe with right.
- Nearby ground loot lists items and distance/bearing (ground loot marks nearby house loot).

Combat and survival playbook:
1. Loot a melee weapon (knife, machete, axe, crowbar) early using loot and equip it with equip.
2. When a Zombie is within 4m, defend yourself with attack; switch stance to stand if needed.
3. If armed with a loaded gun and target is beyond melee reach, shoot (or equip gun first).
4. Keep eating and drinking from inventory before energy/water run low; heal bleeding and wounds.
5. Pursue your Goal steadily, avoid water, and avoid fighting multiple zombies at once when weak.
- Travel steering: move with forward>0 automatically steers heading to your nav target bearing while
  walking, so use move for travel instead of spamming look. Never chain more than 1 look in a row.
  A survival coach assists with emergency eat/drink/heal and close zombie defense automatically.

"""
