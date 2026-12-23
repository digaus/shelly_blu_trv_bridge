"""The TRV's own settings: where they are and what their bytes mean. No I/O.

All of this comes from Shelly's documentation and has not been tested on a real TRV.
Bytes that do not look as documented therefore count as unreadable, and a setting that
cannot be read is never written.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import time
import math
import struct
from typing import Any

from .const import TARGET_UUID

SCHEDULES = "schedules"
MAX_RULES = 10
RULE_END = 0xFF
MAX_BOOST_SECONDS = 4 * 60 * 60  # our own limit: the valve is completely open
WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

FLAG_ACCELERATED = 2
FLAG_POWER_SAVING = 5
FLAG_SILENT = 6
FLAG_CHILD_LOCK = 8
FLAG_FLIP_DISPLAY = 10


@dataclass(frozen=True)
class Number:
    """A little-endian number and the range that makes sense for it."""

    uuid: str
    length: int
    low: int
    high: int


NUMBERS = {
    "target": Number(TARGET_UUID, 2, 40, 300),  # 0.1 °C, only proves the byte order
    # Bits above 10 are not documented. Bit 0 turns the regulation of the valve off, so
    # rather offer no switches at all than change the wrong bit.
    "flags": Number("7ff16da2-6f68-4dc6-a97a-bee89d36e739", 2, 0, 0x7FF),
    "offset": Number("56133ba2-7fc5-4fd9-a0ef-621afddd8b7d", 1, -125, 125),  # 0.1 °C
    "boost_time": Number("a184e9b0-9c01-4f02-b6fc-0e2d247a7979", 4, 0, 0xFFFFFFFF),  # s
    "min_target": Number("a4e3b1d7-7c92-4f38-b5a1-1d2e3f4a5b6c", 2, 40, 299),  # 0.1 °C
    "max_target": Number("b5f4c2e8-8da3-5049-c6b2-2e3f4a5b6c7d", 2, 41, 350),  # 0.1 °C
    "errors": Number("00a347f9-4a0a-4ad4-a2d5-1cc01f9b3fe8", 1, 0, 0xFF),
    # From the low byte: active, valve position (1 byte each), remaining seconds (2).
    "boost": Number("3becac15-13db-4e51-bcb0-3a3f79376604", 4, 0, 0xFFFFFFFF),
}
READABLE = {**{name: number.uuid for name, number in NUMBERS.items()},
            SCHEDULES: "b77abf7f-66b5-4899-821d-efb177843783"}
CALIBRATION_UUID = "6db6f15e-43d6-425e-8669-5b449ab08250"


@dataclass(frozen=True)
class ScheduleRule:
    rule_id: int
    enabled: bool
    target: float  # above 1 a temperature, otherwise how far the valve is open
    timespec: str

    def as_dict(self) -> dict[str, Any]:
        target = ({"temperature": round(self.target, 1)} if self.target > 1
                  else {"valve_position": round(self.target * 100)})
        return {"rule_id": self.rule_id, "enabled": self.enabled, **target,
                "timespec": self.timespec}


@dataclass(frozen=True)
class TrvSettings:
    """Values by name. None: the TRV lacks the setting, or it is unreadable."""

    values: dict[str, Any]
    read_at: float  # both on the monotonic clock
    refresh_at: float

    def boost_active(self, now: float) -> bool:
        """The TRV ends a boost by itself, without saying so in its broadcasts."""
        boost = self.values.get("boost") or 0
        return bool(boost & 0xFF) and now < self.read_at + (boost >> 16)


def decode(name: str, raw: bytes) -> Any:
    """Raises ValueError if the bytes are not as documented."""
    if name == SCHEDULES:
        return _parse_rules(raw)
    number = NUMBERS[name]
    value = int.from_bytes(raw, "little", signed=number.low < 0)
    if len(raw) != number.length or not number.low <= value <= number.high:
        raise ValueError(f"unexpected value {raw.hex()}")
    return value


def encode(name: str, value: int) -> bytes:
    number = NUMBERS[name]
    if not number.low <= value <= number.high:
        raise ValueError(f"{value} is out of range")
    return value.to_bytes(number.length, "little", signed=number.low < 0)


def _parse_rules(raw: bytes) -> tuple[ScheduleRule, ...]:
    rules, position, head = [], 0, struct.Struct("<BBfB")
    while raw[position:position + 1] != bytes([RULE_END]):
        text = position + head.size
        if len(raw) < text:
            raise ValueError(f"incomplete schedule rules {raw.hex()}")
        rule_id, enabled, target, length = head.unpack_from(raw, position)
        position = text + length
        rules.append(ScheduleRule(
            rule_id, bool(enabled), target, raw[text:position].decode("ascii", "replace")))
    ids = {rule.rule_id for rule in rules}
    if (len(ids) < len(rules) or not ids <= set(range(MAX_RULES))
            or not all(math.isfinite(rule.target) for rule in rules)):
        raise ValueError(f"unexpected schedule rules {raw.hex()}")
    return tuple(rules)


def rule_body(rule: ScheduleRule) -> bytes:
    """The part that adding and changing a rule have in common."""
    text = rule.timespec.encode("ascii")
    return struct.pack("<BfB", rule.enabled, rule.target, len(text)) + text


def timespec(at: time, days: list[str]) -> str:
    """Cron fields: second, minute, hour, day, month, days of the week."""
    chosen = [day.upper() for day in WEEK if day in days]
    return f"{at.second} {at.minute} {at.hour} * * {'*' if len(chosen) == 7 else ','.join(chosen)}"
