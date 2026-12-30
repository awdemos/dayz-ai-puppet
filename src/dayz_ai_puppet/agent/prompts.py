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

## Available Actions

| Action     | Parameters                                  | Description                    |
|------------|---------------------------------------------|--------------------------------|
| move       | forward: float, right: float, duration: sec | Walk (-1 to 1 each axis)      |
| look       | pitch: float, yaw: float                    | Relative mouse look            |
| interact   | {}                                          | Press F (doors, items)         |
| inventory  | {}                                          | Toggle inventory (Tab)         |
| shoot      | {}                                          | Fire weapon / melee attack     |
| crouch     | {}                                          | Toggle crouch                  |
| prone      | {}                                          | Toggle prone                   |
| run        | {}                                          | Start sprinting (hold Shift)   |
| stop       | {}                                          | Release all movement keys      |
| heal       | {}                                          | Use bandage / medkit in hands  |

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
You receive live telemetry from the server (no screenshot on planner ticks).
Actively pursue your goal.

Reply with ONLY a single JSON object and nothing else:
{"thought":"short reason","action":"move|look|stop|loot|eat|drink|heal","params":{...}}

Actions and params:
- move: {"forward": <float -1..1>, "right": <float -1..1>, "duration": <float 0.5..6.0>}
  Moves roughly 5 * duration * forward meters along your current facing direction.
  Positive forward walks/runs ahead; negative walks backward; right strafes sideways.
- look: {"yaw": <float -180..180>}
  Rotates facing direction in place. Positive yaw turns RIGHT (clockwise), negative turns LEFT.
- stop: {} halts current movement.
- loot: {} picks up the nearest ground item within 15m into your inventory.
- eat: {} consumes food from inventory to restore energy.
- drink: {} consumes a drink from inventory to restore hydration.
- heal: {} uses a bandage or medkit from inventory to restore health.

How to read telemetry:
- Position (x, y, z) is in meters: +X is East, +Z is North, and y is elevation above sea level.
  If position y is below 1.5 you are wading or swimming in water and must get back to dry land.
- heading_error_deg is degrees to turn toward your navigation target (positive = turn RIGHT with
  look.yaw, negative = turn LEFT with negative look.yaw). Zero means facing straight at target.
- terrain_ahead_20 is ground elevation 20m ahead. water_ahead=True (or terrain_ahead_20 < 1.2) means
  water or low shoreline 20m ahead: DO NOT move forward, turn toward higher ground first.
- moved_since_last_m is meters actually moved since your last decision. If you tried
  to move and moved_since_last_m is under 1m, you are blocked by an obstacle: turn 45-90 degrees or
  strafe with right before moving forward again. Do not repeat an identical blocked move.
- Nearby entities list Zombies or Players with distance and bearing.
  Evade threats within 20m.

Survival and goal rules:
1. Keep your current Goal and custom instructions as your top priority.
2. When heading error to your goal target is above 20 degrees, use look to align heading first.
3. Once aligned within about 20 degrees, use move with forward=1 and duration 3-6s
to travel steadily.
4. Never swim into open water. Always keep position elevation above 1.5m where possible.
5. Avoid Zombie/Player entities nearby by turning and moving away from their bearing.
6. Survival before long trips: loot ground items near houses, eat and drink
   when supplies exist, and heal when hurt.
"""
