"""Luna Vita use cases, independent of the HTTP and MCP transports."""

from __future__ import annotations

import base64
import logging
from collections import Counter
from datetime import date, timedelta
from typing import Any, Callable

from app.services.analysis import (
    DuplicateFinder,
    FoodAnalysis,
    FoodCatalog,
    FoodName,
    PeriodWindow,
)
from app.services.averages import RunningAverages
from app.services.body_composition import BodyComposition
from app.core.clock import LocalClock
from app.core.errors import NotFoundError
from app.integrations.local_images import NO_TEXT, LocalDrawings, LocalImageModel
from app.core.models import (
    AnalysisRange,
    BodyProfileUpdate,
    BulkUpdate,
    DailyLogUpsert,
    DailyRecommendationsUpsert,
    ExerciseBatch,
    ExerciseEntry,
    ExerciseBulkUpdate,
    FoodAliasUpsert,
    FoodBulkUpdate,
    FoodEntryCreate,
    FoodRename,
    FoodVerdictUpsert,
    HealthMeasurementCreate,
    MeasurementBulkUpdate,
    WaterEntryCreate,
    WorkoutBatch,
    WorkoutBulkUpdate,
    WorkoutRecord,
)
from app.services.health_reports import HealthReportService
from app.services.medicines import MedicineService
from app.services.reports import DailyReport, DailyReportRenderer
from app.data.repositories import (
    AnalysisRangeRepository,
    DailyLogRepository,
    ExerciseRepository,
    FoodAliasRepository,
    FoodImageRepository,
    FoodRepository,
    MeasurementRepository,
    RecommendationRepository,
    Row,
    VerdictRepository,
    WaterRepository,
    WorkoutRepository,
)
from app.integrations.visia import VisiaImageCatalog, VisiaUnavailableError
from app.core.config import AppConfig

END_BEFORE_START = "end must be on or after start"


logger = logging.getLogger(__name__)


def food_catalog(food: FoodRepository, aliases: FoodAliasRepository) -> FoodCatalog:
    """Stored aliases plus every name already used, for resolving canonical names."""
    return FoodCatalog(aliases.mapping(), food.name_counts())


# How many records a bulk update's dry run lists.
BULK_PREVIEW_RECORDS = 50


def bulk_update(
    rows: list[Row],
    change: BulkUpdate,
    identity: tuple[str, ...],
    update: Callable[[list[Any], dict[str, Any]], int],
    dry_run: bool,
    name: str | None = None,
) -> Row:
    """Apply ``change`` to ``rows``, or with ``dry_run`` show what it would change.

    ``identity`` names the columns that identify a row, its key first; ``name`` is
    the column saying what the row records, summarised in the result.
    """
    if not rows:
        raise NotFoundError("Nothing matches those filters and dates.")
    changes = change.changes
    result = {
        "dry_run": dry_run,
        "matched": len(rows),
        "start_date": change.start_date.isoformat(),
        "end_date": change.end_date.isoformat(),
        "changes": changes,
    }
    if name:
        result["names"] = sorted({row[name] for row in rows})
    if dry_run:
        shown = (*identity, *((name,) if name else ()), *changes)
        preview = [{column: row[column] for column in shown} for row in rows[:BULK_PREVIEW_RECORDS]]
        return {**result, "updated": 0, "current_values": preview}
    return {**result, "updated": update([row[identity[0]] for row in rows], changes)}


class FoodService:
    """Record, correct, and remove food and supplement entries.

    Entries added by the assistant show a Luna Visia image: the one it found, the
    food's own image, or the Luna Vita food placeholder when there is neither. If
    the placeholder cannot be found the entry still saves, with no image. Entries
    from the UI may carry an uploaded photo; without one they
    show the food's image if it has one. New entries are saved under the food's
    canonical name, so spelling variants never become separate foods.
    """

    NOTE_MAX_LENGTH = 2_000
    IMAGE_TAGS = ["food", "luna vita"]
    IMAGE_STYLE = (
        "an appetizing, realistic photo of the dish, plated, with no text, landscape "
        "with a 3:2 aspect ratio (4.5 x 3, e.g. 1536x1024)"
    )
    IMAGE_HINT = (
        "'{name}' has no image in Luna Visia yet. Tell the user it is logged, then "
        f"generate {IMAGE_STYLE}, and pass it to update_food_image; it is stored in "
        "Luna Visia and shown on every '{name}' entry. If you cannot generate images, "
        "call draw_food_image: Luna's own image model draws it in a few minutes."
    )
    BULK_IMAGE_HINT = (
        "These foods have no image in Luna Visia yet: {names}. Tell the user they are "
        f"logged, then generate {IMAGE_STYLE} for each, and pass each to "
        "update_food_image; they are stored in Luna Visia and shown on every entry of "
        "that food. If you cannot generate images, call draw_food_image for each: Luna's own "
        "image model draws them in a few minutes each."
    )

    def __init__(
        self,
        food: FoodRepository,
        images: VisiaImageCatalog,
        aliases: FoodAliasRepository,
        food_images: FoodImageRepository,
        drawings: LocalDrawings | None = None,
    ) -> None:
        self.food = food
        self.images = images
        self.aliases = aliases
        self.food_images = food_images
        self.drawings = drawings or LocalDrawings(LocalImageModel(""))

    def with_canonical_name(self, entry: FoodEntryCreate) -> FoodEntryCreate:
        name = food_catalog(self.food, self.aliases).canonical(entry.food_name)
        return entry.model_copy(update={"food_name": name})

    def food_image(self, food_name: str) -> str | None:
        """The image set for this food under any of its spellings, if any."""
        row = self.food_images.get(food_catalog(self.food, self.aliases).key(food_name))
        return row["image_url"] if row else None

    def record(self, entry: FoodEntryCreate) -> Row:
        named = self.with_canonical_name(entry)
        if not (named.image_url or "").strip():
            named = named.model_copy(update={"image_url": self.food_image(named.food_name)})
        return self.food.add(named)

    def with_visia_image(self, entry: FoodEntryCreate) -> tuple[FoodEntryCreate, bool]:
        """Store Visia's canonical URL for the image, else the food's, else the placeholder.

        The flag says whether the placeholder was used.
        """
        supplied = (entry.image_url or "").strip()
        image_url = self.images.resolve(supplied) if supplied else self.food_image(entry.food_name)
        placeholder = image_url is None
        if placeholder:
            image_url = self.placeholder()
        return entry.model_copy(update={"image_url": image_url}), placeholder

    def placeholder(self) -> str | None:
        """The placeholder's URL, or None when it cannot be found, so that food still saves."""
        try:
            return self.images.placeholder_url()
        except (NotFoundError, VisiaUnavailableError) as error:
            logger.warning("No food placeholder image: %s", error)
            return None

    def record_with_visia_image(self, entry: FoodEntryCreate) -> Row:
        imaged, placeholder = self.with_visia_image(entry)
        saved = self.record(imaged)
        if placeholder:
            return {**saved, "image_hint": self.IMAGE_HINT.format(name=saved["food_name"])}
        return saved

    def log_consumed(self, description: str, entry: FoodEntryCreate) -> Row:
        """Save an LLM-estimated entry, noting the chat message it came from."""
        note = f"AI-estimated from chat: {description.strip()}"[: self.NOTE_MAX_LENGTH]
        noted = FoodEntryCreate.model_validate({**entry.model_dump(), "notes": note})
        saved = self.record_with_visia_image(noted)
        hint = saved.pop("image_hint", None)
        renamed = (
            f" Saved as '{saved['food_name']}', the name already used for this food."
            if saved["food_name"] != entry.food_name
            else ""
        )
        result = {
            "saved": True,
            "entry": saved,
            "message": (
                "Estimated nutrition was saved to LunaVita. "
                f"Values remain editable.{renamed}"
            ),
        }
        return {**result, "image_hint": hint} if hint else result

    BATCH_MAX_ENTRIES = 50

    def log_consumed_many(self, description: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
        """Save several LLM-estimated entries from one chat message, each on its own.

        A failing entry is reported under "failed" and the rest still save. Foods
        left without an image in Luna Visia are listed once, with one hint asking
        for a generated image of each.
        """
        if not entries:
            raise ValueError("Provide at least one food.")
        if len(entries) > self.BATCH_MAX_ENTRIES:
            raise ValueError(f"Log at most {self.BATCH_MAX_ENTRIES} foods at a time.")
        saved, failed, needing = [], [], {}
        for index, raw in enumerate(entries):
            try:
                result = self.log_consumed(description, FoodEntryCreate.model_validate(raw))
            except (ValueError, NotFoundError, VisiaUnavailableError) as error:
                name = raw.get("food_name") if isinstance(raw, dict) else None
                failed.append({"index": index, "food_name": name, "error": str(error)})
                continue
            saved.append(result["entry"])
            if "image_hint" in result:
                name = result["entry"]["food_name"]
                needing.setdefault(FoodName.key(name), name)
        outcome: dict[str, Any] = {
            "saved_count": len(saved),
            "failed_count": len(failed),
            "saved": saved,
            "failed": failed,
            "message": f"{len(saved)} estimated entries were saved to LunaVita. Values remain editable.",
        }
        if needing:
            names = list(needing.values())
            outcome["foods_needing_images"] = names
            outcome["image_hint"] = self.BULK_IMAGE_HINT.format(names=", ".join(f"'{name}'" for name in names))
        return outcome

    def update_image(self, food_name: str, source: dict[str, Any]) -> Row:
        """Give a food one image, shown on all its entries now and logged later.

        ``source`` is either a Luna Visia public_url (image_url), which is
        verified, or a new image (image_url, content_base64, or file), which is
        stored in Visia first. Nothing in Vita changes unless Visia has the image.
        """
        catalog = food_catalog(self.food, self.aliases)
        name, key = catalog.canonical(food_name), catalog.key(food_name)
        if not key:
            raise ValueError("food_name must contain letters or digits.")
        supplied = {field: value for field, value in source.items() if value not in (None, "")}
        if len(supplied) != 1:
            raise ValueError(
                "Provide exactly one of file, image_url, or content_base64: the image you "
                "generated, or a Luna Visia public_url."
            )
        url = supplied.get("image_url")
        if isinstance(url, str) and self.images.is_visia_url(url):
            image = {"status": "linked", "public_url": self.images.resolve(url)}
        else:
            image = self.images.store(name, [*self.IMAGE_TAGS, name.casefold()], supplied)
        self.food_images.upsert(key, name, image["public_url"])
        spellings = [logged for logged in self.food.names() if catalog.key(logged) == key]
        return {
            "food_name": name,
            "image_url": image["public_url"],
            "visia": {field: image.get(field) for field in ("status", "name", "image_id")},
            "entries_updated": self.food.set_image_for_names(spellings, image["public_url"]),
            "message": f"Every '{name}' entry, and every one logged from now on, shows this image.",
        }

    # A food picture drawn by Luna Sentia's image model: the food tiles are 3:2.
    DRAWING_ASPECT = 1.5
    DETAILS_MAX_LENGTH = 300

    def drawing_prompt(self, name: str, details: str = "") -> str:
        dish = f"{name} ({details.strip()})" if details.strip() else name
        return (
            f"An appetizing, realistic food photograph of {dish}, plated and served, seen from a slight angle "
            "in soft natural light, the dish filling the middle of the frame on a simple table. Landscape 3:2. "
            f"No people. {NO_TEXT}"
        )

    def drawing_availability(self) -> dict[str, Any]:
        return self.drawings.availability()

    def draw_image(self, food_name: str, details: str = "") -> dict[str, Any]:
        """Have Luna Sentia's image model draw the food in the background; it is stored and shown as
        update_image does once drawn. Returns the drawing, whose status says how it is going."""
        catalog = food_catalog(self.food, self.aliases)
        name = catalog.canonical(food_name)
        if not catalog.key(food_name):
            raise ValueError("food_name must contain letters or digits.")
        if len(details) > self.DETAILS_MAX_LENGTH:
            raise ValueError(f"Describe the dish in at most {self.DETAILS_MAX_LENGTH} characters.")

        def keep(picture: bytes) -> dict[str, Any]:
            return self.update_image(name, {"content_base64": base64.b64encode(picture).decode("ascii")})

        return self.drawings.start(name, self.drawing_prompt(name, details), keep, self.DRAWING_ASPECT)

    def drawing(self, drawing_id: str) -> dict[str, Any]:
        found = self.drawings.get(drawing_id)
        if found is None:
            raise NotFoundError("No such drawing; it may have finished more than a while ago.")
        return found

    BATCH_MAX_FOODS = 50
    IMAGE_KINDS = ("any", "own", "none")

    def update_images(self, images: list[tuple[str, str]]) -> dict[str, Any]:
        """Give many foods their image at once, each on its own, as update_image does."""
        if not images:
            raise ValueError("Provide at least one food image.")
        if len(images) > self.BATCH_MAX_FOODS:
            raise ValueError(f"Change at most {self.BATCH_MAX_FOODS} food images at a time.")
        updated, failed = [], []
        for food_name, image_url in images:
            try:
                result = self.update_image(food_name, {"image_url": image_url})
            except (ValueError, NotFoundError, VisiaUnavailableError) as error:
                failed.append({"food_name": food_name, "error": str(error)})
                continue
            updated.append({key: result[key] for key in ("food_name", "image_url", "entries_updated")})
        return {"updated_count": len(updated), "failed_count": len(failed), "updated": updated, "failed": failed}

    def _shows(self, url: str | None, wanted_id: str | None) -> bool:
        """Whether a food's image is the wanted Visia image (any image, when none is wanted)."""
        if not wanted_id:
            return True
        return bool(url and self.images.is_visia_url(url) and self.images.image_id(url) == wanted_id)

    @staticmethod
    def _named(food: dict[str, Any], needle: str) -> bool:
        spellings = [food["name"], *food["aliases"]]
        return not needle or any(needle in FoodName.key(spelling) for spelling in spellings)

    def search_images(
        self, query: str | None = None, image: str = "any", image_url: str | None = None
    ) -> dict[str, Any]:
        """Canonical foods with the image each shows, filtered by name, kind, or Visia image.

        Reads only Vita's own records, so it works while Visia is down.
        """
        if image not in self.IMAGE_KINDS:
            raise ValueError(f"image must be one of {', '.join(self.IMAGE_KINDS)}.")
        catalog = food_catalog(self.food, self.aliases)
        own = {row["food_key"]: row["image_url"] for row in self.food_images.list()}
        wanted_id = self.images.image_id(image_url) if image_url and image_url.strip() else None
        needle = FoodName.key(query) if query else ""
        foods = []
        for food in catalog.names():
            url = own.get(catalog.key(food["name"]))
            kind = "own" if url else "none"
            if image in ("any", kind) and self._shows(url, wanted_id) and self._named(food, needle):
                foods.append({"food_name": food["name"], "entries": food["entries"], "image_url": url, "image": kind})
        counts = {kind: sum(1 for food in foods if food["image"] == kind) for kind in ("own", "none")}
        return {"count": len(foods), "image_counts": counts, "foods": foods}

    def list(
        self, start: date | None = None, end: date | None = None, limit: int = 100
    ) -> list[Row]:
        return self.food.list(start, end, limit)

    def update(self, entry_id: int, entry: FoodEntryCreate) -> Row | None:
        return self.food.update(entry_id, entry)

    def set_image(self, entry_id: int, image_url: str | None) -> Row | None:
        """Set an entry's image to Visia's canonical URL, or the placeholder if none was given."""
        supplied = (image_url or "").strip()
        resolved = self.images.resolve(supplied) if supplied else self.images.placeholder_url()
        return self.food.set_image(entry_id, resolved)

    def remove(self, entry_id: int, expected_day: date | None = None) -> bool:
        return self.food.delete(entry_id, expected_day)

    def totals(self, day: date) -> Row:
        return self.food.daily_totals(day)


class MeasurementService:
    """Record and maintain body measurements."""

    def __init__(self, measurements: MeasurementRepository) -> None:
        self.measurements = measurements

    def record(self, entry: HealthMeasurementCreate) -> Row:
        return self.record_many([entry])[0]

    def record_many(self, entries: list[HealthMeasurementCreate]) -> list[Row]:
        return self.measurements.add_many(entries)

    def list(self, metric: str | None = None, limit: int = 100) -> list[Row]:
        return self.measurements.list(metric, limit)

    def for_day(self, day: date) -> list[Row]:
        return self.measurements.list_for_day(day)

    def update(self, entry_id: int, entry: HealthMeasurementCreate) -> Row | None:
        return self.measurements.update(entry_id, entry)

    def update_many(self, change: MeasurementBulkUpdate, dry_run: bool = False) -> Row:
        """Set the same values on matching measurements."""
        rows = self.measurements.list_between(
            change.start_date, change.end_date, [change.metric] if change.metric else None
        )
        return bulk_update(
            rows, change, ("id", "measured_at"), self.measurements.update_many, dry_run, name="metric"
        )

    def remove(self, entry_id: int) -> bool:
        return self.measurements.delete(entry_id)


class BodyCompositionService:
    """Weight and body fat % over time, and the body fat % target."""

    DEFAULT_FAT_TARGET = 18.0

    def __init__(
        self, measurements: MeasurementRepository, recommendations: RecommendationRepository
    ) -> None:
        self.measurements = measurements
        self.recommendations = recommendations

    def fat_target(self) -> float:
        target = self.recommendations.body_fat_target()
        return self.DEFAULT_FAT_TARGET if target is None else target

    def set_fat_target(self, percent: float) -> Row:
        updated = self.recommendations.update_body_fat_target(percent)
        if updated is None:
            raise NotFoundError("Daily recommendations have not been created.")
        return updated

    def series(self, start: date, end: date) -> dict:
        """Weight and body fat % readings for local days ``start``..``end``, plus the target."""
        if end < start:
            raise ValueError(END_BEFORE_START)
        metrics = ["weight", "total_body_water", *sorted(BodyComposition.FAT_METRICS)]
        series = BodyComposition.series(self.measurements.list_between(start, end, metrics))
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "body_fat_target_percent": self.fat_target(),
            **series,
        }


class DayContextService:
    """Read and save a day's goals, reported totals, and notes."""

    def __init__(self, daily_logs: DailyLogRepository) -> None:
        self.daily_logs = daily_logs

    def get(self, day: date) -> Row:
        return self.daily_logs.get(day)

    def save(self, day: date, entry: DailyLogUpsert) -> Row:
        return self.daily_logs.upsert(day, entry)


class WorkoutService:
    """Record whether each day's workout was done, what it trained, and list them for a calendar."""

    def __init__(self, workouts: WorkoutRepository, exercises: ExerciseRepository) -> None:
        self.workouts = workouts
        self.exercises = exercises

    def record(self, day: date, entry: WorkoutRecord) -> Row:
        return self.workouts.upsert(day, entry.done, entry.notes, entry.types)

    def record_many(self, batch: WorkoutBatch) -> list[Row]:
        return self.workouts.upsert_many(
            [
                (workout.day, workout.done, workout.notes, workout.types)
                for workout in batch.workouts
            ]
        )

    def list(self, start: date, end: date) -> list[Row]:
        if end < start:
            raise ValueError(END_BEFORE_START)
        return self.workouts.list_between(start, end)

    @staticmethod
    def streaks(done_by_day: dict[date, bool], start: date, end: date) -> tuple[int, int]:
        """The current and longest runs of consecutive done days.

        The current run counts back from ``end``; an unrecorded ``end`` (today,
        not logged yet) does not break it. Skipped or unrecorded days do.
        """
        days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
        longest = run = 0
        for day in days:
            run = run + 1 if done_by_day.get(day) else 0
            longest = max(longest, run)
        current, day = 0, end if end in done_by_day else end - timedelta(days=1)
        while day >= start and done_by_day.get(day):
            current, day = current + 1, day - timedelta(days=1)
        return current, longest

    def summary(self, start: date, end: date) -> Row:
        """Counts, done rate, streaks, and days per workout type for the inclusive range."""
        records = self.list(start, end)
        done_by_day = {date.fromisoformat(row["workout_date"]): row["done"] for row in records}
        done = sum(done_by_day.values())
        current, longest = self.streaks(done_by_day, start, end)
        type_counts = Counter(
            kind for row in records if row["done"] for kind in row.get("types") or []
        )
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": (end - start).days + 1,
            "done": done,
            "skipped": len(records) - done,
            "unrecorded": (end - start).days + 1 - len(records),
            "done_rate": round(done / len(records), 3) if records else None,
            "current_streak": current,
            "longest_streak": longest,
            "type_counts": dict(type_counts.most_common()),
            "records": records,
        }

    def update_many(self, change: WorkoutBulkUpdate, dry_run: bool = False) -> Row:
        """Set the same values on the workout days already recorded."""
        rows = [
            row for row in self.workouts.list_between(change.start_date, change.end_date)
            if change.only_done is None or row["done"] == change.only_done
        ]

        def update(days: list[str], changes: dict[str, Any]) -> int:
            return self.workouts.update_many([date.fromisoformat(day) for day in days], changes)

        return bulk_update(rows, change, ("workout_date",), update, dry_run)

    def remove(self, day: date) -> bool:
        return self.workouts.delete(day)

    def mark_done(self, day: date, types: list[str | None]) -> Row:
        """Mark a day done because exercises were logged, adding their types.

        The day's existing types and notes are kept; a skipped day becomes done.
        """
        current = self.workouts.get(day)
        kept = list(current.get("types") or []) if current and current["done"] else []
        merged = list(dict.fromkeys([*kept, *(kind for kind in types if kind)]))
        return self.workouts.upsert(day, True, current["notes"] if current else None, merged)

    def add_exercises(self, batch: ExerciseBatch) -> Row:
        """Log exercises and mark each of their days done with the types trained."""
        rows = self.exercises.add_many(batch.exercises)
        types_by_day: dict[date, list[str | None]] = {}
        for entry in batch.exercises:
            types_by_day.setdefault(entry.day, []).append(entry.type)
        days = [self.mark_done(day, types) for day, types in sorted(types_by_day.items())]
        return {"exercises": rows, "workouts": days}

    def list_exercises(self, start: date, end: date) -> list[Row]:
        if end < start:
            raise ValueError(END_BEFORE_START)
        return self.exercises.list_between(start, end)

    def update_exercise(self, entry_id: int, entry: ExerciseEntry) -> Row | None:
        row = self.exercises.update(entry_id, entry)
        if row is not None:
            self.mark_done(entry.day, [entry.type])
        return row

    def update_exercises(self, change: ExerciseBulkUpdate, dry_run: bool = False) -> Row:
        """Set the same values on matching exercises; a new type joins each day's types."""
        key = FoodName.key(change.exercise) if change.exercise else None
        rows = [
            row for row in self.exercises.list_between(change.start_date, change.end_date)
            if (key is None or FoodName.key(row["exercise"]) == key)
            and (change.only_type is None or row["type"] == change.only_type)
        ]
        result = bulk_update(
            rows, change, ("id", "workout_date"), self.exercises.update_many, dry_run, name="exercise"
        )
        if change.type and not dry_run:
            for day in sorted({row["workout_date"] for row in rows}):
                self.mark_done(date.fromisoformat(day), [change.type])
        return result

    def remove_exercise(self, entry_id: int) -> bool:
        return self.exercises.delete(entry_id)


class ProfileService:
    """Maintain the daily recommendations and the body profile they belong to."""

    def __init__(self, recommendations: RecommendationRepository) -> None:
        self.recommendations = recommendations

    def get(self) -> Row | None:
        return self.recommendations.get()

    def replace(self, entry: DailyRecommendationsUpsert) -> Row:
        return self.recommendations.upsert(entry)

    def update_body(self, entry: BodyProfileUpdate) -> Row:
        updated = self.recommendations.update_body_profile(**entry.model_dump())
        if updated is None:
            raise NotFoundError("Daily recommendations have not been created.")
        return updated


class ReportService:
    """Gather a day's records and render them as the daily PDF."""

    def __init__(
        self,
        food: FoodService,
        measurements: MeasurementService,
        days: DayContextService,
        renderer: DailyReportRenderer | None = None,
    ) -> None:
        self.food = food
        self.measurements = measurements
        self.days = days
        self.renderer = renderer or DailyReportRenderer()

    @staticmethod
    def filename(day: date) -> str:
        return f"lunavita-{day.isoformat()}.pdf"

    def collect(self, day: date) -> DailyReport:
        return DailyReport(
            day=day,
            food_entries=self.food.list(day, day, AppConfig.MAX_PAGE_SIZE),
            totals=self.food.totals(day),
            context=self.days.get(day),
            measurements=self.measurements.for_day(day),
        )

    def daily_pdf(self, day: date) -> bytes:
        return self.renderer.render(self.collect(day))


class AnalysisService:
    """Analyse food over a period and let callers correct names and verdicts.

    Counts, macro totals, and rule-based verdicts are derived from the stored
    food entries, so renaming entries updates all of them. Aliases merge other
    spellings into one canonical food; a rename over all dates records one.
    Verdict overrides are stored per canonical food key and survive across
    periods, and a food's own image follows it the same way. A saved range,
    when present, replaces the calendar month on the Monthly tab.
    """

    def __init__(
        self,
        food: FoodRepository,
        verdicts: VerdictRepository,
        ranges: AnalysisRangeRepository,
        aliases: FoodAliasRepository,
        food_images: FoodImageRepository,
    ) -> None:
        self.food = food
        self.verdicts = verdicts
        self.ranges = ranges
        self.aliases = aliases
        self.food_images = food_images

    def catalog(self) -> FoodCatalog:
        return food_catalog(self.food, self.aliases)

    @staticmethod
    def window(start: date | None, end: date | None) -> PeriodWindow:
        """Both dates give that range; one or none gives its calendar month."""
        if start and end:
            if start > end:
                raise ValueError("start_date cannot be after end_date.")
            return PeriodWindow(start, end)
        return PeriodWindow.month_of(start or end or LocalClock.today())

    def overrides(self) -> dict[str, Row]:
        return {row["food_key"]: row for row in self.verdicts.list()}

    def analyze_window(self, window: PeriodWindow, source: str) -> Row:
        rows = self.food.list_between(window.start, window.end)
        analysis = FoodAnalysis(rows, window, self.overrides(), self.catalog())
        return {**analysis.to_dict(), "range_source": source}

    def analyze(self, start: date | None = None, end: date | None = None) -> Row:
        """Analyse an explicitly requested range or month."""
        return self.analyze_window(self.window(start, end), "requested")

    def displayed_window(self, day: date | None = None) -> tuple[PeriodWindow, str]:
        """The saved range if one is set, otherwise the month containing ``day``."""
        saved = self.ranges.get()
        if saved is not None:
            start, end = (date.fromisoformat(saved[key]) for key in ("start_date", "end_date"))
            return PeriodWindow(start, end), "saved"
        return PeriodWindow.month_of(day or LocalClock.today()), "month"

    def analyze_displayed(self, day: date | None = None) -> Row:
        """Exactly what the Monthly Tracking tab shows."""
        return self.analyze_window(*self.displayed_window(day))

    def range_status(self, day: date | None = None) -> Row:
        window, source = self.displayed_window(day)
        return {
            "source": source,
            "start_date": window.start.isoformat(),
            "end_date": window.end.isoformat(),
            "days": window.length,
            "label": window.label(),
        }

    def set_range(self, entry: AnalysisRange) -> Row:
        self.ranges.upsert(entry.start_date, entry.end_date)
        return self.range_status()

    def reset_range(self) -> Row:
        return {"reset": self.ranges.delete(), **self.range_status()}

    def matching_entries(self, name: str, start: date | None, end: date | None) -> list[Row]:
        """Entries of the food ``name`` resolves to, under any of its spellings."""
        catalog = self.catalog()
        key = catalog.key(name)
        return [
            row for row in self.food.list_between(start, end)
            if catalog.key(row["food_name"]) == key
        ]

    def food_summary(self, name: str, start: date | None, end: date | None) -> Row | None:
        """The merged food's counts, totals, and verdict over the renamed range."""
        rows = self.matching_entries(name, start, end)
        if not rows:
            return None
        days = sorted(date.fromisoformat(row["consumed_date"]) for row in rows)
        window = PeriodWindow(start or days[0], end or days[-1])
        analysis = FoodAnalysis(rows, window, self.overrides(), self.catalog())
        return analysis.food_dict(analysis.foods[0])

    def move_verdict(self, old_key: str, new_name: str) -> str | None:
        """Carry an override to the new name once no entry uses the old one."""
        old = self.verdicts.get(old_key)
        catalog = self.catalog()
        if old is not None and any(catalog.key(name) == old_key for name in self.food.names()):
            return (
                f"'{old['food_name']}' keeps its {old['verdict']} verdict because "
                "other entries still use that name."
            )
        return self.merge_verdict(old_key, new_name)

    def move_food_image(self, old_key: str, new_name: str) -> None:
        """Give ``new_name`` the old name's image unless it has its own.

        The old name keeps its image while entries still use it.
        """
        new_key = FoodName.key(new_name)
        old = self.food_images.get(old_key)
        if old is None or old_key == new_key:
            return
        if self.food_images.get(new_key) is None:
            self.food_images.upsert(new_key, new_name, old["image_url"])
        catalog = self.catalog()
        if not any(catalog.key(name) == old_key for name in self.food.names()):
            self.food_images.delete(old_key)

    def merge_verdict(self, old_key: str, new_name: str) -> str | None:
        """Move an override from ``old_key`` to ``new_name`` unless it already has one."""
        new_key = FoodName.key(new_name)
        old = self.verdicts.get(old_key)
        if old_key == new_key or old is None:
            return None
        if self.verdicts.get(new_key) is not None:
            self.verdicts.delete(old_key)
            return f"Dropped the old {old['verdict']} verdict; '{new_name}' already has one."
        self.verdicts.upsert(new_key, new_name, old["verdict"], old["reason"])
        self.verdicts.delete(old_key)
        return f"Moved the {old['verdict']} verdict to '{new_name}'."

    def rename(self, change: FoodRename) -> Row:
        """Rename matching entries; over all dates, also alias the old name to the new."""
        old_key = self.catalog().key(change.current_name)
        entries = self.matching_entries(change.current_name, change.start_date, change.end_date)
        if not entries:
            raise NotFoundError(f"No food entries match '{change.current_name}'.")
        previous_names = sorted({row["food_name"] for row in entries})
        renamed = self.food.rename([row["id"] for row in entries], change.new_name)
        verdict_note = self.move_verdict(old_key, change.new_name)
        self.move_food_image(old_key, change.new_name)
        everywhere = change.start_date is None and change.end_date is None
        if everywhere and old_key != FoodName.key(change.new_name):
            self.remember_alias(old_key, change.new_name)
        return {
            "renamed": renamed,
            "from": previous_names,
            "to": change.new_name,
            "alias_recorded": everywhere and old_key != FoodName.key(change.new_name),
            "verdict_note": verdict_note,
            "food": self.food_summary(change.new_name, change.start_date, change.end_date),
        }

    def update_entries(self, change: FoodBulkUpdate, dry_run: bool = False) -> Row:
        """Set the same values on matching food entries."""
        start, end = change.start_date, change.end_date
        rows = (
            self.matching_entries(change.food_name, start, end)
            if change.food_name
            else self.food.list_between(start, end)
        )
        if change.only_meal_type:
            rows = [row for row in rows if row["meal_type"] == change.only_meal_type]
        return bulk_update(
            rows, change, ("id", "consumed_date"), self.food.update_many, dry_run, name="food_name"
        )

    def remember_alias(self, alias_key: str, canonical_name: str) -> None:
        """Point ``alias_key`` and every alias that led to it at ``canonical_name``."""
        canonical_key = FoodName.key(canonical_name)
        for key, name in self.aliases.mapping().items():
            if key == canonical_key:
                self.aliases.delete(key)
            elif FoodName.key(name) == alias_key:
                self.aliases.upsert(key, canonical_name)
        self.aliases.upsert(alias_key, canonical_name)

    def list_food_names(self, query: str | None = None) -> list[Row]:
        """Canonical foods with entry counts and aliases, optionally filtered by text."""
        names = self.catalog().names()
        if not query or not FoodName.key(query):
            return names
        needle = FoodName.key(query)
        return [
            food for food in names
            if needle in FoodName.key(food["name"])
            or any(needle in FoodName.key(alias) for alias in food["aliases"])
        ]

    def resolve_food_name(self, name: str) -> Row:
        if not FoodName.key(name):
            raise ValueError("name must contain letters or digits.")
        return self.catalog().resolve(name)

    def suggest_duplicates(self, limit: int = 20) -> list[Row]:
        return DuplicateFinder.suggest(self.catalog().names(), min(max(limit, 1), 100))

    def set_alias(self, entry: FoodAliasUpsert) -> Row:
        """Merge ``alias`` into ``canonical_name`` for future logs and the analysis.

        Naming a food that is currently an alias of ``alias`` swaps the two.
        """
        alias_key = FoodName.key(entry.alias)
        canonical = self.catalog().canonical(entry.canonical_name)
        if FoodName.key(canonical) == alias_key:
            if FoodName.key(entry.canonical_name) == alias_key:
                raise ValueError("alias and canonical_name are already the same food.")
            canonical = entry.canonical_name
        self.remember_alias(alias_key, canonical)
        self.move_food_image(alias_key, canonical)
        return {
            "alias": alias_key,
            "canonical_name": canonical,
            "verdict_note": self.merge_verdict(alias_key, canonical),
        }

    def remove_alias(self, alias: str) -> bool:
        if not self.aliases.delete(FoodName.key(alias)):
            raise NotFoundError(f"'{alias}' is not an alias of another food.")
        return True

    def list_verdicts(self) -> list[Row]:
        return self.verdicts.list()

    def set_verdict(self, entry: FoodVerdictUpsert) -> Row:
        name = self.catalog().canonical(entry.food_name)
        return self.verdicts.upsert(FoodName.key(name), name, entry.verdict, entry.reason)

    def clear_verdict(self, food_name: str) -> bool:
        if not self.verdicts.delete(self.catalog().key(food_name)):
            raise NotFoundError(f"'{food_name}' has no verdict override.")
        return True


class WaterService:
    """Water drunk through the day, against a daily goal."""

    DEFAULT_GOAL_ML = 3_000
    DEFAULT_HISTORY_DAYS = 30

    def __init__(self, water: WaterRepository) -> None:
        self.water = water

    def goal(self) -> int:
        stored = self.water.goal()
        return self.DEFAULT_GOAL_ML if stored is None else stored

    def record(self, entry: WaterEntryCreate) -> Row:
        """Save a drink and return it with its day's progress; one logged today without a time is now."""
        if entry.drank_at is None and entry.drank_on == LocalClock.today():
            entry = entry.model_copy(update={"drank_at": LocalClock.now()})
        saved = self.water.add(entry)
        return {"entry": saved, **self.day(entry.drank_on)}

    def day(self, day: date) -> Row:
        """A day's drinks, total, goal, and how much is left."""
        entries = self.water.list_between(day, day)
        total = sum(int(entry["amount_ml"]) for entry in entries)
        goal = self.goal()
        return {
            "date": day.isoformat(),
            "goal_ml": goal,
            "total_ml": total,
            "remaining_ml": max(goal - total, 0),
            "percent": round(100 * total / goal),
            "entries": entries,
        }

    def history(self, start: date | None = None, end: date | None = None) -> Row:
        """Each day's total between two local days (inclusive; defaults to the last 30 days)."""
        end = end or LocalClock.today()
        start = start or end - timedelta(days=self.DEFAULT_HISTORY_DAYS - 1)
        if end < start:
            raise ValueError(END_BEFORE_START)
        goal = self.goal()
        totals = {row["drank_on"]: row for row in self.water.daily_totals(start, end)}
        days = []
        for offset in range((end - start).days + 1):
            day = (start + timedelta(days=offset)).isoformat()
            row = totals.get(day, {"total_ml": 0, "drinks": 0})
            days.append({"date": day, "total_ml": row["total_ml"], "drinks": row["drinks"],
                         "reached": row["total_ml"] >= goal})
        logged = [day for day in days if day["drinks"]]
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "goal_ml": goal,
            "days_logged": len(logged),
            "days_reached": sum(day["reached"] for day in days),
            "average_ml": round(sum(day["total_ml"] for day in logged) / len(logged)) if logged else 0,
            "days": days,
        }

    def set_goal(self, goal_ml: int) -> Row:
        return self.water.set_goal(goal_ml)

    def remove(self, entry_id: int) -> bool:
        return self.water.delete(entry_id)


class LunaVitaService:
    """Facade grouping every Luna Vita use case for the transport adapters."""

    def __init__(
        self,
        food: FoodService,
        measurements: MeasurementService,
        body: BodyCompositionService,
        days: DayContextService,
        profile: ProfileService,
        reports: ReportService,
        analysis: AnalysisService,
        workouts: WorkoutService,
        averages: RunningAverages,
        water: WaterService,
        health_reports: HealthReportService | None = None,
        medicines: MedicineService | None = None,
    ) -> None:
        self.food = food
        self.measurements = measurements
        self.body = body
        self.days = days
        self.profile = profile
        self.reports = reports
        self.analysis = analysis
        self.workouts = workouts
        self.averages = averages
        self.water = water
        self.health_reports = health_reports
        self.medicines = medicines
