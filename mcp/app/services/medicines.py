"""Medicines the person takes: picked from their prescriptions in Luna Lexia, and logged each day as taken or
missed, the way workouts are logged as done or skipped."""

from datetime import date
from typing import Any

from app.core.errors import NotFoundError
from app.core.models import MedicineCreate, MedicineUpdate
from app.data.repositories import MedicineRepository
from app.integrations.lexia import LexiaHealthReports, LexiaUnavailableError

Row = dict[str, Any]
NO_MEDICINE = "No tracked medicine has that id."


def due_on(medicine: Row, day: date) -> bool:
    """Whether a tracked medicine is to be taken on a day: between its first and last days, either open."""
    start, end = medicine.get("start_date"), medicine.get("end_date")
    return bool(medicine["active"]) and (not start or start <= day.isoformat()) and (not end or day.isoformat() <= end)


class MedicineService:
    def __init__(self, medicines: MedicineRepository, lexia: LexiaHealthReports | None = None) -> None:
        self.medicines = medicines
        self.lexia = lexia

    def overview(self, today: date) -> Row:
        """The medicines tracked, and every one prescribed in Luna Lexia to pick from.

        Each prescribed one says whether it is tracked (``tracked_id``) and whether its course has ended. When
        Lexia is off or away, the tracked ones still come, with ``lexia_error`` saying why the others do not.
        """
        tracked = self.medicines.all()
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
        return self.medicines.track(entry)

    def update(self, medicine_id: int, change: MedicineUpdate) -> Row:
        row = self.medicines.update(medicine_id, change.model_dump(exclude_none=True))
        if row is None:
            raise NotFoundError(NO_MEDICINE)
        return row

    def doses(self, start: date, end: date) -> list[Row]:
        if end < start:
            raise ValueError("end cannot be before start.")
        return self.medicines.doses_between(start, end)

    def log(self, medicine_id: int, day: date, taken: bool) -> Row:
        if self.medicines.get(medicine_id) is None:
            raise NotFoundError(NO_MEDICINE)
        return self.medicines.log(medicine_id, day, taken)

    def clear(self, medicine_id: int, day: date) -> bool:
        return self.medicines.clear(medicine_id, day)

    def due(self, day: date) -> Row:
        """The tracked medicines to take on a day, each with when (``remind_at``) and whether it was logged:
        ``taken`` is true, false (missed), or null (not logged yet)."""
        doses = {row["medicine_id"]: row["taken"] for row in self.medicines.doses_between(day, day)}
        medicines = [{**row, "taken": doses.get(row["id"])} for row in self.medicines.all() if due_on(row, day)]
        return {"day": day.isoformat(), "medicines": medicines}

    def find(self, name_or_id: str | int) -> Row:
        """A tracked medicine by its id, or by its name (case and spacing ignored, a part of it is enough)."""
        rows = self.medicines.all()
        if isinstance(name_or_id, int) or str(name_or_id).isdigit():
            match = next((row for row in rows if row["id"] == int(name_or_id)), None)
        else:
            wanted = " ".join(str(name_or_id).casefold().split())
            match = next((row for row in rows if row["active"] and wanted in row["name"].casefold()), None)
        if match is None:
            raise NotFoundError(f"No tracked medicine matches {name_or_id!r}.")
        return match
