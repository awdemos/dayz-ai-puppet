"""Relationship memory, trust, proposal handshakes, and alliance behavior for AI survivors."""

from __future__ import annotations

import json
import math
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from dayz_ai_puppet.live.policy import DRINK_CLASSES, FOOD_CLASSES, MED_CLASSES

ALLIANCE_TRUST_MIN = 18.0
TRADE_TRUST_MIN = 2.0
NON_AGGR_TRUST_MIN = -20.0

VALID_PACTS = {"alliance", "non_aggression", "trade"}
PACT_DURATIONS_S = {"alliance": 600.0, "non_aggression": 600.0, "trade": 300.0}


@dataclass
class Relationship:
    target_id: str
    label: str = ""
    trust: float = 12.0
    encounters: int = 0
    last_seen_ts: float = 0.0
    turns: list[dict[str, Any]] = field(default_factory=list)
    pact_type: str = ""
    pact_until: float = 0.0
    trade_item: str = ""
    executed_trades: list[str] = field(default_factory=list)
    pending_offer_type: str = ""


class RelationshipBook:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.rels: dict[str, Relationship] = {}
        self.dirty = False
        if path and path.exists():
            self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        now = time.time()
        for tid, d in (raw or {}).items():
            try:
                r = Relationship(
                    target_id=tid,
                    label=str(d.get("label", "")),
                    trust=float(d.get("trust", 12.0)),
                    encounters=int(d.get("encounters", 0)),
                    last_seen_ts=float(d.get("last_seen_ts", 0.0)),
                    turns=list(d.get("turns", []))[-8:],
                    pact_type=str(d.get("pact_type", "")),
                    pact_until=float(d.get("pact_until", 0.0)),
                    trade_item=str(d.get("trade_item", "")),
                    executed_trades=list(d.get("executed_trades", []))[-20:],
                    pending_offer_type=str(d.get("pending_offer_type", "")),
                )
                if r.pact_until and r.pact_until <= now:
                    r.pact_type = ""
                    r.pact_until = 0.0
                self.rels[tid] = r
            except Exception:
                continue

    def save(self) -> None:
        if not self.path:
            return
        items = sorted(self.rels.items(), key=lambda kv: kv[1].last_seen_ts, reverse=True)[:60]
        payload = {k: asdict(v) for k, v in items}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
            self.dirty = False
        except OSError:
            pass

    def get(self, target_id: str, label: str = "") -> Relationship:
        if target_id not in self.rels:
            self.rels[target_id] = Relationship(target_id=target_id, label=label or target_id)
            self.dirty = True
        rel = self.rels[target_id]
        if label and label != target_id and rel.label in ("", target_id):
            rel.label = label
        return rel

    def note_seen(self, target_id: str, label: str, now: float) -> None:
        rel = self.get(target_id, label)
        if rel.last_seen_ts == 0.0 or now - rel.last_seen_ts > 60.0:
            rel.encounters += 1
            self.dirty = True
        rel.last_seen_ts = now
        if label and label != target_id:
            rel.label = label

    def add_trust(self, target_id: str, delta: float) -> float:
        rel = self.get(target_id)
        rel.trust = max(-100.0, min(100.0, round(rel.trust + delta, 2)))
        self.dirty = True
        return rel.trust

    def record_turn(self, target_id: str, speaker_label: str, text: str, now: float) -> None:
        rel = self.get(target_id)
        rel.turns.append({"who": speaker_label[:40], "text": text[:180], "ts": round(now, 1)})
        rel.turns = rel.turns[-8:]
        self.dirty = True

    def history_text(self, target_id: str, limit: int = 6) -> str:
        rel = self.rels.get(target_id)
        if not rel or not rel.turns:
            return "(no prior conversation yet)"
        return "\n".join(f"{t['who']}: {t['text']}" for t in rel.turns[-limit:])

    def active_pact(self, target_id: str, now: float) -> str:
        rel = self.rels.get(target_id)
        if not rel or not rel.pact_type:
            return ""
        if rel.pact_until and rel.pact_until <= now:
            rel.pact_type = ""
            rel.pact_until = 0.0
            self.dirty = True
            return ""
        return rel.pact_type

    def active_alliance_partner(self, now: float) -> str:
        best_id = ""
        best_until = 0.0
        for tid, rel in self.rels.items():
            if self.active_pact(tid, now) == "alliance" and rel.pact_until > best_until:
                best_id = tid
                best_until = rel.pact_until
        return best_id

    def form_pact(
        self, target_id: str, pact_type: str, now: float, duration_s: float, trade_item: str = ""
    ) -> None:
        rel = self.get(target_id)
        rel.pact_type = pact_type
        rel.pact_until = now + duration_s
        if trade_item:
            rel.trade_item = trade_item
        rel.pending_offer_type = ""
        self.dirty = True

    def mark_trade_executed(self, target_id: str, marker: str) -> None:
        rel = self.get(target_id)
        if marker not in rel.executed_trades:
            rel.executed_trades.append(marker)
            rel.executed_trades = rel.executed_trades[-20:]
        self.dirty = True

    def summary(self, now: float, limit: int = 5) -> list[dict[str, Any]]:
        items = sorted(
            self.rels.values(),
            key=lambda r: max(r.last_seen_ts, r.pact_until),
            reverse=True,
        )
        out = []
        for r in items[:limit]:
            ptype = self.active_pact(r.target_id, now)
            out.append(
                {
                    "target_id": r.target_id,
                    "label": r.label,
                    "trust": round(r.trust, 1),
                    "pact": ptype or "none",
                    "pact_left_s": round(max(0.0, r.pact_until - now), 0) if ptype else 0,
                    "trade_item": r.trade_item if ptype == "trade" else "",
                }
            )
        return out


def default_gift_item(msg_text: str) -> str:
    low = str(msg_text or "").lower()
    if any(k in low for k in ("bandage", "med", "heal", "dressing")):
        return "BandageDressing"
    if any(k in low for k in ("water", "drink", "cola", "soda", "thirst")):
        return "SodaCan_Cola"
    return "Pear"


def find_trade_item(inventory: list[str], preferred: str = "") -> str:
    inv = list(inventory or [])
    if preferred and preferred in inv:
        return preferred
    counts = Counter(inv)
    food_drinks = FOOD_CLASSES | DRINK_CLASSES
    for it, cnt in sorted(counts.items(), key=lambda kv: -kv[1]):
        if cnt >= 2 and it in food_drinks:
            return it
    for it in inv:
        if it in MED_CLASSES:
            return it
    for it in inv:
        if it in food_drinks:
            return it
    return ""


def fuzzy_has_phrase(low: str, phrases: tuple[str, ...]) -> bool:
    import difflib

    if any(p in low for p in phrases):
        return True
    words = low.split()
    for p in phrases:
        if " " in p:
            # Multi-word phrase typo check against sliding windows of matching word count.
            n = len(p.split())
            for i in range(max(0, len(words) - n + 1)):
                cand = " ".join(words[i : i + n])
                if difflib.SequenceMatcher(None, cand, p).ratio() >= 0.86:
                    return True
        elif len(p) >= 4:
            short = [w.strip(".,!?;:'\"") for w in words if len(w) >= 4]
            if difflib.get_close_matches(p, short, n=1, cutoff=0.8):
                return True
    return False


def classify_human_intent(text: str) -> str:
    low = str(text or "").lower()
    if fuzzy_has_phrase(
        low,
        (
            "alliance",
            "ally",
            "team up",
            "team with",
            "stick together",
            "work together",
            "be friends",
            "friends",
            "follow me",
            "come with",
        ),
    ):
        return "alliance"
    if fuzzy_has_phrase(
        low,
        (
            "trade",
            "barter",
            "spare",
            "have any",
            "got any",
            "food",
            "water",
            "ammo",
            "supplies",
        ),
    ):
        return "trade"
    if fuzzy_has_phrase(
        low,
        (
            "peace",
            "truce",
            "friendly",
            "non-aggression",
            "non aggression",
            "don't shoot",
            "dont shoot",
            "no harm",
        ),
    ):
        return "non_aggression"
    return "chat"


def is_affirmative(text: str) -> bool:
    low = str(text or "").strip().lower()
    words = set(low.replace(",", " ").replace(".", " ").replace("!", " ").split())
    return (
        bool(
            words
            & {
                "yes",
                "yeah",
                "yep",
                "sure",
                "ok",
                "okay",
                "deal",
                "agreed",
                "absolutely",
                "indeed",
            }
        )
        or "sounds good" in low
        or "let's do" in low
        or "lets do" in low
        or "i'm in" in low
    )


def _result(
    decision: str,
    trust: float,
    pact_type: str = "",
    trade_item: str = "",
    proposal_type: str = "",
    proposal_item: str = "",
    ack_type: str = "",
    apply_pact_now: bool = False,
) -> dict[str, Any]:
    return {
        "decision": decision,
        "trust": round(trust, 1),
        "pact_type": pact_type,
        "trade_item": trade_item,
        "proposal_type": proposal_type,
        "proposal_item": proposal_item,
        "ack_type": ack_type,
        "apply_pact_now": apply_pact_now,
    }


def evaluate_negotiation(
    book: RelationshipBook,
    speaker_id: str,
    speaker_label: str,
    msg_text: str,
    inventory: list[str],
    now: float,
    proposal_type: str = "",
    proposal_item: str = "",
    ack_type: str = "",
    ack_item: str = "",
    is_human: bool = False,
    initiative: bool = False,
) -> dict[str, Any]:
    """Pure rule evaluation mutating only trust/pact fields on the target RelationshipBook."""
    rel = book.get(speaker_id, speaker_label)
    trust = rel.trust

    # 1. Handshake acknowledgement from a bot answering our proposal.
    if ack_type:
        if ack_type.startswith("accept_"):
            pact = ack_type[len("accept_") :]
            if pact in VALID_PACTS:
                dur = PACT_DURATIONS_S[pact]
                book.form_pact(speaker_id, pact, now, dur, ack_item if pact == "trade" else "")
                book.add_trust(speaker_id, 5.0)
                return _result(
                    f"confirmed_{pact}",
                    rel.trust,
                    pact,
                    ack_item if pact == "trade" else "",
                    apply_pact_now=False,
                )
        return _result("proposal_declined", rel.trust, proposal_type="", ack_type="")

    # 2. Direct bot proposal arriving in feed -> decide accept or decline.
    if proposal_type in VALID_PACTS:
        ptype = proposal_type
        if ptype == "alliance" and (
            book.active_pact(speaker_id, now) == "alliance" or trust >= ALLIANCE_TRUST_MIN
        ):
            dur = PACT_DURATIONS_S[ptype]
            book.form_pact(speaker_id, ptype, now, dur)
            book.add_trust(speaker_id, 5.0)
            return _result("accept_alliance", rel.trust, ptype, ack_type="accept_alliance")
        if ptype == "non_aggression" and trust >= NON_AGGR_TRUST_MIN:
            dur = PACT_DURATIONS_S[ptype]
            book.form_pact(speaker_id, ptype, now, dur)
            book.add_trust(speaker_id, 5.0)
            return _result(
                "accept_non_aggression", rel.trust, ptype, ack_type="accept_non_aggression"
            )
        if ptype == "trade" and trust >= TRADE_TRUST_MIN:
            item = find_trade_item(inventory, proposal_item) or default_gift_item(msg_text)
            if item:
                dur = PACT_DURATIONS_S[ptype]
                book.form_pact(speaker_id, ptype, now, dur, item)
                book.add_trust(speaker_id, 12.0)
                return _result(
                    "accept_trade",
                    rel.trust,
                    ptype,
                    item,
                    ack_type="accept_trade",
                    apply_pact_now=True,
                )
        # Friendly decline still builds a little trust through honest communication.
        book.add_trust(speaker_id, 2.0)
        reason_kind = ptype
        return _result(f"decline_{reason_kind}", rel.trust, "", ack_type=f"decline_{reason_kind}")

    # 3. Human text (or bot chat with explicit initiative flag).
    if is_human:
        ptype = classify_human_intent(msg_text)
        if rel.pending_offer_type and is_affirmative(msg_text):
            ptype = rel.pending_offer_type
        rel.pending_offer_type = ""

        if ptype == "alliance":
            if book.active_pact(speaker_id, now) == "alliance" or trust >= 10.0:
                dur = PACT_DURATIONS_S["alliance"]
                book.form_pact(speaker_id, "alliance", now, dur)
                book.add_trust(speaker_id, 5.0)
                return _result("accept_alliance", rel.trust, "alliance", apply_pact_now=False)
            book.add_trust(speaker_id, 2.0)
            return _result("decline_alliance", rel.trust)
        if ptype == "trade":
            item = find_trade_item(inventory) or default_gift_item(msg_text)
            if item and trust >= -5.0:
                dur = PACT_DURATIONS_S["trade"]
                book.form_pact(speaker_id, "trade", now, dur, item)
                book.add_trust(speaker_id, 10.0)
                return _result("accept_trade", rel.trust, "trade", item, apply_pact_now=True)
            book.add_trust(speaker_id, 2.0)
            return _result("decline_trade", rel.trust)
        if ptype == "non_aggression":
            dur = PACT_DURATIONS_S["non_aggression"]
            book.form_pact(speaker_id, "non_aggression", now, dur)
            book.add_trust(speaker_id, 5.0)
            return _result("accept_non_aggression", rel.trust, "non_aggression")

        # Friendly general chat.
        book.add_trust(speaker_id, 2.5)
        return _result("chat", rel.trust)

    # 4. Bot initiated contact on cooldown (initiative=True) or plain bot chat.
    if initiative:
        active = book.active_pact(speaker_id, now)
        if active == "alliance" and trust >= 16.0:
            book.form_pact(speaker_id, "alliance", now, PACT_DURATIONS_S["alliance"])
            return _result("refresh_alliance", rel.trust, "alliance")
        if trust >= 14.0:
            rel.pending_offer_type = "alliance"
            book.dirty = True
            return _result("propose_alliance", rel.trust, proposal_type="alliance")
        item = find_trade_item(inventory)
        if item and trust >= 5.0:
            rel.pending_offer_type = "trade"
            book.dirty = True
            return _result("propose_trade", rel.trust, proposal_type="trade", proposal_item=item)
        if trust >= 0.0:
            rel.pending_offer_type = "non_aggression"
            book.dirty = True
            return _result("propose_non_aggression", rel.trust, proposal_type="non_aggression")

    book.add_trust(speaker_id, 2.5)
    return _result("chat", rel.trust)


def pact_move_action(
    gs: Any, pact_partner_pos: tuple[float, float, float] | None, follow_dist_m: float = 16.0
) -> dict[str, Any] | None:
    if pact_partner_pos is None:
        return None
    dx = float(pact_partner_pos[0]) - gs.position[0]
    dz = float(pact_partner_pos[2]) - gs.position[2]
    dist = math.hypot(dx, dz)
    if dist <= follow_dist_m:
        return None
    bearing = math.degrees(math.atan2(dx, dz)) % 360.0
    if gs.move_remaining >= 3.0:
        return {"action": "none", "bearing": round(bearing, 1), "dist": round(dist, 1)}
    duration = max(2.0, min(5.0, dist / 5.0))
    return {
        "action": "move",
        "params": {
            "forward": 1.0,
            "duration": round(duration, 2),
            "heading_bearing": round(bearing, 1),
        },
    }
