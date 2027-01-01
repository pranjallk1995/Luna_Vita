"""Medicines the person takes: picked from their prescriptions in Luna Lexia, and each dose of the day logged as
taken or missed, the way workouts are logged as done or skipped."""

from datetime import date, datetime, timedelta
from typing import Any

from app.core.clock import LocalClock
from app.core.doses import day_doses, medicine_times
from app.core.errors import NotFoundError
from app.core.models import MedicineCreate, MedicineUpdate
from app.data.repositories import MedicineRepository
from app.integrations.lexia import LexiaHealthReports, LexiaUnavailableError

Row = dict[str, Any]
NO_MEDICINE = "No tracked medicine has that id."
ALL_DOSES = "all"
# "I took it" up to this long before a dose's time is about that dose.
EARLY = timedelta(hours=1)


def due_on(medicine: Row, day: date) -> bool:
    """Whether a tracked medicine is to be taken on a day: between its first and last days, either open."""
    start, end = medicine.get("start_date"), medicine.get("end_date")
    return bool(medicine["active"]) and (not start or start <= day.isoformat()) and (not end or day.isoformat() <= end)


class MedicineService:
    def __init__(self, medicines: MedicineRepository, lexia: LexiaHealthReports | None = None) -> None:
        self.medicines = medicines
        self.lexia = lexia

    @staticmethod
    def shown(row: Row) -> Row:
        """A tracked medicine with its doses of the day, however it was tracked."""
        return {**{key: value for key, value in row.items() if key != "remind_at"}, "dose_times": medicine_times(row)}

    def tracked(self) -> list[Row]:
        return [self.shown(row) for row in self.medicines.all()]

    def get(self, medicine_id: int) -> Row:
        row = self.medicines.get(medicine_id)
        if row is None:
            raise NotFoundError(NO_MEDICINE)
        return self.shown(row)

    def overview(self, today: date) -> Row:
        """The medicines tracked, and every one prescribed in Luna Lexia to pick from.

        Each prescribed one says whether it is tracked (``tracked_id``) and whether its course has ended. When
        Lexia is off or away, the tracked ones still come, with ``lexia_error`` saying why the others do not.
        """
        tracked = self.tracked()
        by_source = {row["source_key"]: row for row in tracked if row["source_key"]}
        prescribed, error = [], None
        if self.lexia is None or not self.lexia.enabled:
            error = "Prescriptions are off: set LUNALEXIA_API_TOKEN in Luna Vita to the same value as in Luna Lexia."
        else:
            try:
                prescribed = self.lexia.prescriptions()
            except LexiaUnavailableError as failure:
                error = str(failure)
        for medicine in prescribed:
            row = by_source.get(medicine["source_key"])
            medicine["tracked_id"] = row["id"] if row and row["active"] else None
            medicine["ended"] = bool(medicine["end_date"] and medicine["end_date"] < today.isoformat())
        return {"today": today.isoformat(), "tracked": tracked, "prescribed": prescribed, "lexia_error": error}

    def track(self, entry: MedicineCreate) -> Row:
        return self.shown(self.medicines.track(entry))

    def update(self, medicine_id: int, change: MedicineUpdate) -> Row:
        row = self.medicines.update(medicine_id, change.model_dump(exclude_none=True))
        if row is None:
            raise NotFoundError(NO_MEDICINE)
        return self.shown(row)

    def doses(self, start: date, end: date) -> list[Row]:
        if end < start:
            raise ValueError("end cannot be before start.")
        return self.medicines.doses_between(start, end)

    def logged(self, day: date) -> dict[int, dict[str, bool]]:
        """A day's logged doses: medicine id -> slot -> taken."""
        found: dict[int, dict[str, bool]] = {}
        for row in self.medicines.doses_between(day, day):
            found.setdefault(row["medicine_id"], {})[row["slot"]] = row["taken"]
        return found

    def log(self, medicine_id: int, day: date, taken: bool, slot: str | None = None, now: datetime | None = None) -> list[Row]:
        """Log a day's dose, or ``"all"`` of them, and return what was logged.

        Without a ``slot`` it is the medicine's only dose, or today the one due about now (see ``dose_now``).
        """
        times = self.get(medicine_id)["dose_times"]
        logged = self.logged(day).get(medicine_id, {})
        if slot == ALL_DOSES:
            slots = [dose["slot"] for dose in day_doses(times, logged)]
        elif slot is None:
            slots = [self.dose_now(times, logged, day, now or LocalClock.now())]
        elif slot in times or slot in logged:
            slots = [slot]
        else:
            raise ValueError(f"It is not taken at {slot}; its doses are: {', '.join(times)}.")
        return [self.medicines.log(medicine_id, day, each, taken) for each in slots]

    @staticmethod
    def dose_now(times: dict[str, str], logged: dict[str, bool], day: date, now: datetime) -> str:
        """Which dose "I took it" means: the only one, else today's latest one due by about now and not logged."""
        if len(times) == 1:
            return next(iter(times))
        which = f"Say which dose: {', '.join(times)}, or {ALL_DOSES}."
        if day != now.date():
            raise ValueError(f"It is taken {len(times)} times a day. {which}")
        open_slots = [slot for slot in times if slot not in logged]
        if not open_slots:
            raise ValueError(f"All of today's doses are logged. {which}")
        soon = now + EARLY
        latest = soon.strftime("%H:%M") if soon.date() == day else "23:59"
        due = [slot for slot in open_slots if times[slot] <= latest]
        return max(due, key=times.__getitem__) if due else open_slots[0]

    def clear(self, medicine_id: int, day: date, slot: str | None = None) -> bool:
        return self.medicines.clear(medicine_id, day, slot)

    def due(self, day: date) -> Row:
        """The tracked medicines to take on a day, each with its ``doses``: slot, time (``at``), and ``taken``:
        true, false (missed), or null (not logged yet).

        ``taken`` and ``remind_at`` beside them sum up the day for an app that reminds once per medicine (Luna
        Socia): null until every dose is logged, and the time of the first one that is not.
        """
        logged = self.logged(day)
        medicines = []
        for row in self.tracked():
            if not due_on(row, day):
                continue
            doses = day_doses(row["dose_times"], logged.get(row["id"], {}))
            waiting = [dose["at"] for dose in doses if dose["taken"] is None]
            medicines.append({
                **row, "doses": doses,
                "remind_at": min(waiting) if waiting else doses[-1]["at"],
                "taken": None if waiting else all(dose["taken"] for dose in doses),
            })
        return {"day": day.isoformat(), "medicines": medicines}

    def find(self, name_or_id: str | int) -> Row:
        """A tracked medicine by its id, or by its name (case and spacing ignored, a part of it is enough)."""
        rows = self.tracked()
        if isinstance(name_or_id, int) or str(name_or_id).isdigit():
            match = next((row for row in rows if row["id"] == int(name_or_id)), None)
        else:
            wanted = " ".join(str(name_or_id).casefold().split())
            match = next((row for row in rows if row["active"] and wanted in row["name"].casefold()), None)
        if match is None:
            raise NotFoundError(f"No tracked medicine matches {name_or_id!r}.")
        return match
