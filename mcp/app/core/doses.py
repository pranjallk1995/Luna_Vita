"""When in the day a medicine is taken: its doses, each a part of the day with a time.

A prescription prints a schedule such as "1-1-0-1" (morning, noon, evening, night), or "1-0-1" (morning, noon,
night); one without it may still say how often ("thrice a day"). A medicine's dose times are a dict in the order
of the day, e.g. {"morning": "08:00", "noon": "14:00", "night": "22:00"}.
"""

import re
from typing import Any, Literal, get_args

Slot = Literal["morning", "noon", "evening", "night"]
SLOTS: tuple[str, ...] = get_args(Slot)
DEFAULT_TIMES = {"morning": "08:00", "noon": "14:00", "evening": "18:00", "night": "22:00"}

AMOUNT = r"(?:\d{1,2}(?:[./]\d+)?|[½¼¾])"
SCHEDULE = re.compile(rf"(?<![\w.]){AMOUNT}(?:\s*[-–—]\s*{AMOUNT}){{2,3}}(?![\w.])")
# How often, when no schedule is printed; the first that matches decides.
FREQUENCIES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), slots)
    for pattern, slots in (
        (r"\b(qid|qds|four times|4 times|every 6 hours)\b", SLOTS),
        (r"\b(tds|tid|thrice|three times|3 times|every 8 hours)\b", ("morning", "noon", "night")),
        (r"\b(bd|bid|twice|two times|2 times|every 12 hours)\b", ("morning", "night")),
    )
)
ONCE = ("night",)


def scheduled_slots(schedule: str | None) -> tuple[str, ...]:
    """The parts of the day a printed schedule gives a dose to; empty when it is not one."""
    found = SCHEDULE.search(schedule or "")
    if not found:
        return ()
    amounts = re.findall(AMOUNT, found.group())
    names = SLOTS if len(amounts) == 4 else ("morning", "noon", "night")
    return tuple(name for name, amount in zip(names, amounts) if not re.fullmatch(r"0+(?:[./]0+)?", amount))


def ordered(times: dict[str, str]) -> dict[str, str]:
    return {slot: times[slot] for slot in SLOTS if slot in times}


def dose_times(schedule: str | None, frequency: str | None = None) -> dict[str, str]:
    """The doses of a day from the printed schedule, else from how often; once, at night, when neither says."""
    slots = scheduled_slots(schedule) or next(
        (slots for pattern, slots in FREQUENCIES if pattern.search(frequency or "")), ONCE
    )
    return {slot: DEFAULT_TIMES[slot] for slot in slots}


def medicine_times(medicine: dict[str, Any]) -> dict[str, str]:
    """A tracked medicine's doses. One tracked before doses had times follows its schedule, and keeps the one
    reminder time it had when that was changed from 22:00."""
    if medicine.get("dose_times"):
        return ordered(medicine["dose_times"])
    times = dose_times(medicine.get("dose_schedule"))
    remind_at = medicine.get("remind_at")
    if len(times) == 1 and remind_at and remind_at != DEFAULT_TIMES["night"]:
        return dict.fromkeys(times, remind_at)
    return times


def day_doses(times: dict[str, str], logged: dict[str, bool]) -> list[dict[str, Any]]:
    """A day's doses: each with its slot, time, and ``taken`` (None: not logged).

    A dose logged at a time of day that is no longer scheduled still counts: it stands in for one of today's
    doses not logged that day, so changing when a medicine is taken does not turn its past into missing doses.
    """
    moved = [slot for slot in SLOTS if slot in logged and slot not in times]
    unlogged = [slot for slot in times if slot not in logged]
    dropped = unlogged[len(unlogged) - min(len(moved), len(unlogged)):]
    return [
        {"slot": slot, "at": times.get(slot, DEFAULT_TIMES[slot]), "taken": logged.get(slot)}
        for slot in SLOTS if (slot in times and slot not in dropped) or slot in moved
    ]
