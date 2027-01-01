"""Read the person's health reports from Luna Lexia, where their lab report PDFs are stored.

Lexia reads each lab report into its ``health_report`` schema: the lab, the dates, and
every test with its result, unit, and reference range. Vita reads them over Luna
Sentia's private network with Lexia's private token, naming the person whose reports
to read, the same way Luna Fiora reads Lexia; nothing is copied into Vita's database.
"""

import re
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from app.core import tenancy
from app.core.doses import dose_times
from app.core.errors import NotFoundError

DOCUMENT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


STRENGTH = re.compile(r"(\d+(?:\.\d+)?)\s*(mcg|mg|g|ml|iu|%)", re.IGNORECASE)
PRINTED_END = re.compile(r"end date:\s*([a-z]{3} \d{1,2}, \d{4})", re.IGNORECASE)
DURATION = re.compile(r"(\d+)\s*(day|week|month)", re.IGNORECASE)
DURATION_DAYS = {"day": 1, "week": 7, "month": 30}


def strength_text(value: str | None) -> str | None:
    """"5MG" as "5 mg"; anything else as printed."""
    found = STRENGTH.search(value or "")
    return f"{found.group(1)} {found.group(2).lower()}" if found else (value or "").strip() or None


def medicine_name(medication: dict[str, Any]) -> str:
    """"Atorvastatin 5 mg": the generic name with its strength, else the printed name's first part."""
    name = (medication.get("generic_name") or "").strip() or (medication.get("name") or "").split("-")[0].strip()
    name = name[:1].upper() + name[1:].lower() if name.isupper() else name
    strength = strength_text(medication.get("strength"))
    # A name that already says its strength ("Vitamin D3 60000 IU") keeps it once.
    amount = STRENGTH.search(strength or "")
    return f"{name} {strength}" if strength and not (amount and amount.group(1) in name) else name


def last_day(medication: dict[str, Any], start: date | None) -> date | None:
    """The last day to take it: the printed end date, else the start plus its duration; None until review."""
    printed = PRINTED_END.search(medication.get("instructions") or "")
    if printed:
        try:
            return datetime.strptime(printed.group(1).title(), "%b %d, %Y").date()
        except ValueError:
            pass
    length = DURATION.search(medication.get("duration") or "")
    if start and length:
        return start + timedelta(days=int(length.group(1)) * DURATION_DAYS[length.group(2).lower()] - 1)
    return None


def as_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


class LexiaUnavailableError(RuntimeError):
    """Raised when Luna Lexia cannot be reached or refuses Vita's token."""


class LexiaHealthReports:
    """The ``health_report`` documents one person keeps in Luna Lexia, and their files."""

    DOC_TYPE = "health_report"
    # What Vita keeps of each Lexia record.
    FIELDS = ("document_id", "name", "title", "summary", "document_date", "issuer", "review_flags", "public_url", "updated_at")

    def __init__(self, api_url: str, api_token: str, timeout: float = 15.0, transport: httpx.BaseTransport | None = None) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_token = api_token
        self.timeout = timeout
        self.transport = transport

    @property
    def enabled(self) -> bool:
        return bool(self.api_url and self.api_token)

    def _get(self, path: str, **params: Any) -> httpx.Response:
        if not self.enabled:
            raise LexiaUnavailableError(
                "Health reports are off: set LUNALEXIA_API_TOKEN in Luna Vita to the same value as in Luna Lexia."
            )
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
                response = client.get(
                    f"{self.api_url}{path}",
                    params=params or None,
                    headers={"Authorization": f"Bearer {self.api_token}", tenancy.USER_HEADER: tenancy.current()},
                )
        except httpx.TransportError as error:
            raise LexiaUnavailableError(f"Luna Lexia is unavailable, so health reports cannot be read: {error}") from error
        if response.status_code == 401:
            raise LexiaUnavailableError("Luna Lexia rejected Luna Vita's LUNALEXIA_API_TOKEN; set the same value in both apps.")
        if response.status_code >= 400:
            raise LexiaUnavailableError(f"Luna Lexia could not read health reports (HTTP {response.status_code}).")
        return response

    def reports(self) -> list[dict[str, Any]]:
        """Every visible health report, with the results Lexia extracted, newest first."""
        try:
            documents = self._get("/api/metadata", doc_type=self.DOC_TYPE).json()["documents"]
        except (ValueError, KeyError) as error:
            raise LexiaUnavailableError(f"Luna Lexia answered with an unreadable document list: {error}") from error
        reports = [self.report(document) for document in documents if document.get("doc_type") == self.DOC_TYPE]
        return sorted(reports, key=lambda report: (report["date"] or "", report["updated_at"] or ""), reverse=True)

    @classmethod
    def report(cls, document: dict[str, Any]) -> dict[str, Any]:
        details = document.get("extracted") or {}
        report = {key: document.get(key) for key in cls.FIELDS}
        report["document_id"] = str(report["document_id"])
        report["review_flags"] = report["review_flags"] or []
        report["date"] = details.get("collection_date") or details.get("report_date") or document.get("document_date")
        for key in ("lab_name", "patient_name", "patient_age", "patient_gender", "package_name", "collection_date",
                    "report_date", "report_status", "referred_by", "sample_types"):
            report[key] = details.get(key)
        report["lab_name"] = report["lab_name"] or document.get("issuer")
        report["pending_tests"] = details.get("pending_tests") or []
        report["results"] = [dict(result) for result in details.get("results") or [] if result.get("test_name")]
        return report

    def lab_tests(self) -> dict[str, str]:
        """What each lab test measures, by test key, as Lexia explains them; empty when it cannot say.

        The explanations only add to the reports, so a Lexia without them (before 2.4.0),
        or one that fails to answer, leaves them out instead of failing the reports.
        """
        try:
            response = self._get("/api/lab-tests")
            tests = response.json().get("tests") or {}
        except (LexiaUnavailableError, ValueError, AttributeError):
            return {}
        return {
            key: entry["about"]
            for key, entry in tests.items()
            if isinstance(entry, dict) and isinstance(entry.get("about"), str) and entry["about"].strip()
        }

    # Where Lexia keeps prescriptions: a consultation's summary, or a medical record.
    PRESCRIPTION_TYPES = ("consultation_summary", "medical_record")

    def prescriptions(self) -> list[dict[str, Any]]:
        """Every medicine prescribed in this person's consultations, newest prescription first.

        Each one is ready to track (see ``MedicineCreate``), with where it came from:
        ``source_key`` is the document and the medicine, so it is tracked only once.
        """
        medicines = []
        for doc_type in self.PRESCRIPTION_TYPES:
            try:
                documents = self._get("/api/metadata", doc_type=doc_type).json()["documents"]
            except (ValueError, KeyError) as error:
                raise LexiaUnavailableError(f"Luna Lexia answered with an unreadable document list: {error}") from error
            for document in documents:
                if document.get("doc_type") == doc_type:
                    medicines += self.prescribed(document)
        return sorted(medicines, key=lambda medicine: (medicine["prescribed_on"] or "", medicine["name"]), reverse=True)

    @staticmethod
    def prescribed(document: dict[str, Any]) -> list[dict[str, Any]]:
        details = document.get("extracted") or {}
        prescribed_on = as_date(details.get("consultation_date") or document.get("document_date"))
        doctor = details.get("doctor")
        found = []
        for medication in details.get("medications") or []:
            if not (medication.get("generic_name") or medication.get("name")):
                continue
            start = as_date(medication.get("start_date")) or prescribed_on
            name = medicine_name(medication)
            end = last_day(medication, start)
            found.append({
                "name": name,
                "printed_name": medication.get("name"),
                "strength": strength_text(medication.get("strength")),
                "form": (medication.get("form") or "").strip().lower() or None,
                "timing": medication.get("timing"),
                "dose_schedule": medication.get("dose_schedule"),
                "dose_times": dose_times(medication.get("dose_schedule"), medication.get("frequency")),
                "duration": medication.get("duration"),
                "instructions": medication.get("instructions"),
                "start_date": start.isoformat() if start else None,
                "end_date": end.isoformat() if end else None,
                "prescribed_on": prescribed_on.isoformat() if prescribed_on else None,
                "prescribed_by": " · ".join(part for part in (doctor, details.get("hospital") or document.get("issuer")) if part) or None,
                "source_document_id": str(document.get("document_id")),
                "source_name": document.get("name"),
                "source_key": f"{document.get('document_id')}:{re.sub(r'[^0-9a-z]+', '', name.casefold())}",
            })
        return found

    def file(self, document_id: str) -> tuple[bytes, str, str]:
        """The original PDF of one of this person's health reports: bytes, media type, and filename."""
        if not DOCUMENT_ID.fullmatch(document_id or ""):
            raise NotFoundError("No such health report.")
        report = next((report for report in self.reports() if report["document_id"].lower() == document_id.lower()), None)
        if report is None:
            raise NotFoundError("No such health report in Luna Lexia.")
        response = self._get(f"/api/public/documents/{report['document_id']}")
        return response.content, response.headers.get("content-type", "application/pdf"), report["name"] or "health-report.pdf"
