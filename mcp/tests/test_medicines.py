"""Tests for medicines: picked from prescriptions in Luna Lexia, logged each day as taken or missed."""

import unittest
from datetime import date

import httpx
from pydantic import ValidationError

from app.core.errors import NotFoundError
from app.core.models import MedicineCreate, MedicineUpdate
from app.integrations.lexia import LexiaHealthReports, last_day, medicine_name, strength_text
from app.services.medicines import MedicineService, due_on

TOKEN = "lexia-test-token-with-at-least-32-characters"
NOVEMBER_2025 = "5f6e2a7b-1c3d-4e5f-8a9b-0c1d2e3f4a5b"
NOVEMBER_2026 = "6a7b8c9d-2e3f-4a5b-9c0d-1e2f3a4b5c6d"

# Two consultations as Lexia reads them (7 December 2026): a 10-day course, and one until the doctor's review.
CONSULTATIONS = [
    {"document_id": NOVEMBER_2025, "name": "Consultation_2025_11_24.pdf", "doc_type": "consultation_summary",
     "document_date": "2025-11-24", "issuer": "Narayana one Health",
     "extracted": {"doctor": "Dr. A", "hospital": "Narayana one Health", "consultation_date": "2025-11-24", "medications": [
         {"form": "Capsule", "name": "PROPRANOLOL-CAPSULE-20MG-BETACAP TR", "timing": "Orally After Food", "duration": "10 Days",
          "strength": "20MG", "frequency": "Daily", "start_date": "2025-11-24", "generic_name": "Propranolol",
          "instructions": "Capsule Orally After Food For 10 Days Qty: 10 Start Date: Nov 24, 2025 End Date: Dec 03, 2025",
          "dose_schedule": "0-0-0-1"}]}},
    {"document_id": NOVEMBER_2026, "name": "Consultation_2026_11_27.pdf", "doc_type": "consultation_summary",
     "document_date": "2026-11-27", "issuer": "Narayana Clinic",
     "extracted": {"doctor": "Dr. A", "hospital": "Narayana Clinic", "consultation_date": "2026-11-27", "medications": [
         {"form": "TABLET", "name": "ATORVASTATIN-TABLET-5MG-TONACT", "timing": "at bed time", "duration": "till review",
          "strength": "5MG", "frequency": "Once daily", "start_date": "2026-11-27", "generic_name": "ATORVASTATIN",
          "instructions": "Once daily ( 0 - 0 - 0 - 1 ) tablet orally at bed time till review | Start Date: Nov 27, 2026",
          "dose_schedule": "0-0-0-1"}, {"name": "", "generic_name": ""}]}},
]


def lexia(documents=CONSULTATIONS, status=200):
    def answer(request: httpx.Request) -> httpx.Response:
        kind = request.url.params.get("doc_type")
        return httpx.Response(status, json={"documents": [d for d in documents if d["doc_type"] == kind]})

    return LexiaHealthReports("http://lexia", TOKEN, transport=httpx.MockTransport(answer))


class FakeMedicines:
    """MedicineRepository in memory."""

    def __init__(self):
        self.rows, self.doses = [], {}

    def all(self):
        return sorted(self.rows, key=lambda row: (not row["active"], row["name"], row["id"]))

    def get(self, medicine_id):
        return next((row for row in self.rows if row["id"] == medicine_id), None)

    def track(self, entry):
        values = entry.model_dump(mode="json")
        row = next((row for row in self.rows if values["source_key"] and row["source_key"] == values["source_key"]), None)
        if row:
            row["active"] = True
            return row
        row = {**values, "id": len(self.rows) + 1, "active": True}
        self.rows.append(row)
        return row

    def update(self, medicine_id, changes):
        row = self.get(medicine_id)
        if row:
            row.update(changes)
        return row

    def doses_between(self, start, end):
        return [{"medicine_id": key[0], "dose_date": key[1], "taken": taken} for key, taken in sorted(self.doses.items())
                if start.isoformat() <= key[1] <= end.isoformat()]

    def log(self, medicine_id, day, taken):
        self.doses[(medicine_id, day.isoformat())] = taken
        return {"medicine_id": medicine_id, "dose_date": day.isoformat(), "taken": taken}

    def clear(self, medicine_id, day):
        return self.doses.pop((medicine_id, day.isoformat()), None) is not None


class PrescriptionTests(unittest.TestCase):
    def test_names_strengths_and_last_days(self):
        self.assertEqual(medicine_name({"generic_name": "ATORVASTATIN", "strength": "5MG"}), "Atorvastatin 5 mg")
        self.assertEqual(medicine_name({"name": "PAN-40-TABLET", "strength": None}), "Pan")
        self.assertEqual(medicine_name({"generic_name": "Vitamin D3 60000 IU", "strength": "60000 IU"}), "Vitamin D3 60000 IU")
        self.assertEqual(strength_text("0.5MG"), "0.5 mg")
        # A printed end date wins; otherwise the start plus the duration, counting the first day.
        self.assertEqual(last_day({"instructions": "End Date: Dec 03, 2025", "duration": "5 Days"}, date(2025, 11, 24)), date(2025, 12, 3))
        self.assertEqual(last_day({"duration": "2 weeks"}, date(2026, 1, 1)), date(2026, 1, 14))
        self.assertIsNone(last_day({"duration": "till review"}, date(2026, 11, 27)))

    def test_every_prescribed_medicine_newest_first(self):
        medicines = lexia().prescriptions()
        self.assertEqual([m["name"] for m in medicines], ["Atorvastatin 5 mg", "Propranolol 20 mg"])
        atorvastatin, propranolol = medicines
        self.assertEqual((atorvastatin["start_date"], atorvastatin["end_date"]), ("2026-11-27", None))
        self.assertEqual((propranolol["start_date"], propranolol["end_date"]), ("2025-11-24", "2025-12-03"))
        self.assertEqual(atorvastatin["timing"], "at bed time")
        self.assertEqual(atorvastatin["form"], "tablet")
        self.assertEqual(atorvastatin["prescribed_by"], "Dr. A · Narayana Clinic")
        self.assertEqual(atorvastatin["source_key"], f"{NOVEMBER_2026}:atorvastatin5mg")
        # What a prescription gives is what tracking takes.
        MedicineCreate.model_validate(atorvastatin)


class MedicineServiceTests(unittest.TestCase):
    def setUp(self):
        self.repository = FakeMedicines()
        self.service = MedicineService(self.repository, lexia())

    def test_pick_from_prescriptions_then_log_like_workouts(self):
        today = date(2026, 12, 8)
        overview = self.service.overview(today)
        self.assertIsNone(overview["lexia_error"])
        atorvastatin, propranolol = overview["prescribed"]
        self.assertFalse(atorvastatin["ended"])
        self.assertTrue(propranolol["ended"])
        self.assertIsNone(atorvastatin["tracked_id"])

        tracked = self.service.track(MedicineCreate.model_validate(atorvastatin))
        self.assertEqual(tracked["remind_at"], "22:00")
        # Picking it again tracks the same one.
        self.assertEqual(self.service.track(MedicineCreate.model_validate(atorvastatin))["id"], tracked["id"])
        self.assertEqual(self.service.overview(today)["prescribed"][0]["tracked_id"], tracked["id"])

        self.assertEqual(self.service.due(today)["medicines"][0]["taken"], None)
        self.service.log(tracked["id"], today, True)
        self.assertTrue(self.service.due(today)["medicines"][0]["taken"])
        self.service.log(tracked["id"], today, False)
        self.assertIs(self.service.due(today)["medicines"][0]["taken"], False)
        self.assertTrue(self.service.clear(tracked["id"], today))
        self.assertEqual(self.service.doses(today, today), [])
        with self.assertRaises(NotFoundError):
            self.service.log(99, today, True)

        # No longer tracked: not due, not ticked, its log kept.
        self.service.log(tracked["id"], today, True)
        self.service.update(tracked["id"], MedicineUpdate(active=False))
        self.assertEqual(self.service.due(today)["medicines"], [])
        self.assertIsNone(self.service.overview(today)["prescribed"][0]["tracked_id"])
        self.assertEqual(len(self.service.doses(today, today)), 1)

    def test_due_only_within_the_course(self):
        course = {"active": True, "start_date": "2025-11-24", "end_date": "2025-12-03"}
        self.assertTrue(due_on(course, date(2025, 11, 24)))
        self.assertTrue(due_on(course, date(2025, 12, 3)))
        self.assertFalse(due_on(course, date(2025, 12, 4)))
        self.assertFalse(due_on(course, date(2025, 11, 23)))
        self.assertTrue(due_on({"active": True, "start_date": None, "end_date": None}, date(2030, 1, 1)))
        self.assertFalse(due_on({"active": False, "start_date": None, "end_date": None}, date(2030, 1, 1)))

    def test_found_by_name_or_id(self):
        today = date(2026, 12, 8)
        row = self.service.track(MedicineCreate.model_validate(self.service.overview(today)["prescribed"][0]))
        self.assertEqual(self.service.find("atorvastatin")["id"], row["id"])
        self.assertEqual(self.service.find(str(row["id"]))["id"], row["id"])
        with self.assertRaises(NotFoundError):
            self.service.find("insulin")

    def test_tracked_ones_still_come_when_lexia_is_away(self):
        self.service.track(MedicineCreate(name="Vitamin D3", source_key=None))
        away = MedicineService(self.repository, lexia(status=503)).overview(date(2026, 12, 8))
        self.assertEqual([row["name"] for row in away["tracked"]], ["Vitamin D3"])
        self.assertEqual(away["prescribed"], [])
        self.assertIn("could not read", away["lexia_error"])
        off = MedicineService(self.repository, LexiaHealthReports("", "")).overview(date(2026, 12, 8))
        self.assertIn("LUNALEXIA_API_TOKEN", off["lexia_error"])

    def test_what_tracking_takes(self):
        with self.assertRaises(ValidationError):
            MedicineCreate(name=" ")
        with self.assertRaises(ValidationError):
            MedicineCreate(name="X", remind_at="24:00")
        with self.assertRaises(ValidationError):
            MedicineCreate(name="X", start_date=date(2026, 2, 1), end_date=date(2026, 1, 1))
        self.assertEqual(MedicineUpdate(active=False).model_dump(exclude_none=True), {"active": False})


if __name__ == "__main__":
    unittest.main()
