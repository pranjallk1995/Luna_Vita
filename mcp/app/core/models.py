"""Validated request models shared by the MCP tools and HTTP routes."""

import re
import unicodedata
from datetime import date, datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.clock import LocalClock
from app.core.doses import Slot

START_AFTER_END = "start_date cannot be after end_date."

MealType = Literal["breakfast", "lunch", "dinner", "snack", "other"]
Sex = Literal["male", "female", "other"]
VerdictKind = Literal["prefer", "avoid", "neutral"]
WorkoutType = Literal[
    "legs", "back", "chest", "shoulders", "biceps", "triceps", "forearms", "core", "cardio",
    "upper_body", "lower_body", "full_body",
]


class SafeText:
    """Strip text and reject emojis or control characters in stored food text."""

    EMOJI_PATTERN = re.compile(
        "[\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]"
    )

    @classmethod
    def clean(cls, value: str | None, *, required: bool = False) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if cls.EMOJI_PATTERN.search(text):
            raise ValueError("Food entry text cannot contain emojis.")
        if any(
            unicodedata.category(character).startswith("C")
            and character not in {"\n", "\t"}
            for character in text
        ):
            raise ValueError("Food entry text contains unsupported characters.")
        if required and not text:
            raise ValueError("Food name and quantity cannot be blank.")
        return text


class LocalTimestampModel(BaseModel):
    """Interpret timezone-free client timestamps as Asia/Kolkata local time."""

    @field_validator("consumed_at", "measured_at", check_fields=False)
    @classmethod
    def localize_timestamp(cls, value: datetime | None) -> datetime | None:
        return LocalClock.localize(value) if value is not None else None


class FoodEntryCreate(LocalTimestampModel):
    food_name: str = Field(min_length=1, max_length=200)
    quantity: str = Field(min_length=1, max_length=300)
    meal_type: MealType = "other"
    calories: int = Field(ge=0, le=100_000)
    protein_g: float = Field(ge=0, le=10_000)
    carbs_g: float = Field(ge=0, le=10_000)
    fat_g: float = Field(ge=0, le=10_000)
    natural_sugar_g: float = Field(ge=0, le=10_000)
    added_sugar_g: float = Field(ge=0, le=10_000)
    image_url: str | None = Field(default=None, max_length=2_000_000)
    consumed_at: datetime | None = None
    consumed_date: date | None = None
    time_label: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2_000)

    @field_validator("food_name", "quantity", "time_label", "notes")
    @classmethod
    def reject_unsafe_text(cls, value: str | None) -> str | None:
        """Reject emojis and control characters from editable food text."""
        return SafeText.clean(value)

    @field_validator("food_name", "quantity")
    @classmethod
    def require_nonblank_text(cls, value: str) -> str:
        return SafeText.clean(value, required=True)

    @property
    def effective_consumed_date(self) -> date:
        """The calendar day this entry belongs to, defaulting to today."""
        if self.consumed_date:
            return self.consumed_date
        return self.consumed_at.date() if self.consumed_at else LocalClock.today()


class HealthMeasurementCreate(LocalTimestampModel):
    metric: str = Field(min_length=1, max_length=100)
    value: float
    unit: str = Field(min_length=1, max_length=50)
    measured_at: datetime | None = None
    time_label: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2_000)

    @field_validator("metric")
    @classmethod
    def normalize_metric(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("unit")
    @classmethod
    def normalize_unit(cls, value: str) -> str:
        return value.strip()


class HealthMeasurementBatchCreate(BaseModel):
    measurements: list[HealthMeasurementCreate] = Field(min_length=1, max_length=20)


class WaterEntryCreate(BaseModel):
    """One drink of water: how much, on which local day, and when if known."""

    amount_ml: int = Field(gt=0, le=5_000)
    drank_on: date | None = None
    drank_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=500)

    @field_validator("drank_at")
    @classmethod
    def localize_time(cls, value: datetime | None) -> datetime | None:
        return LocalClock.localize(value) if value is not None else None

    @model_validator(mode="after")
    def day_matches_time(self) -> "WaterEntryCreate":
        if self.drank_on is None:
            self.drank_on = self.drank_at.date() if self.drank_at else LocalClock.today()
        elif self.drank_at is not None and self.drank_at.date() != self.drank_on:
            raise ValueError("drank_at must fall on drank_on.")
        return self


class WaterGoalUpdate(BaseModel):
    """The daily water goal, in millilitres."""

    goal_ml: int = Field(ge=500, le=10_000)


class WorkoutRecord(BaseModel):
    """Whether the day's workout was done, what it trained, and an optional note."""

    done: bool
    notes: str | None = Field(default=None, max_length=2_000)
    types: list[WorkoutType] = Field(default_factory=list, max_length=12)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str | None) -> str | None:
        return SafeText.clean(value) or None

    @field_validator("types")
    @classmethod
    def unique_types(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def types_need_a_done_workout(self) -> "WorkoutRecord":
        if self.types and not self.done:
            raise ValueError("Workout types can only be recorded for a done workout.")
        return self


class WorkoutDay(WorkoutRecord):
    """One day's workout record inside a batch."""

    day: date


class WorkoutBatch(BaseModel):
    """Several days' workout records saved together; a day may appear once."""

    workouts: list[WorkoutDay] = Field(min_length=1, max_length=366)

    @model_validator(mode="after")
    def unique_days(self) -> "WorkoutBatch":
        days = [workout.day for workout in self.workouts]
        if len(days) != len(set(days)):
            raise ValueError("Each day can appear only once in a workout batch.")
        return self


class ExerciseEntry(BaseModel):
    """One exercise done on a day: what, which type, and its sets, load, or duration."""

    day: date
    exercise: str = Field(min_length=1, max_length=120)
    type: WorkoutType | None = None
    sets: int | None = Field(default=None, ge=1, le=100)
    reps: int | None = Field(default=None, ge=1, le=1_000)
    weight_kg: float | None = Field(default=None, ge=0, le=1_000)
    duration_min: float | None = Field(default=None, gt=0, le=1_440)
    notes: str | None = Field(default=None, max_length=2_000)

    @field_validator("exercise")
    @classmethod
    def require_exercise_name(cls, value: str) -> str:
        return SafeText.clean(value, required=True)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str | None) -> str | None:
        return SafeText.clean(value) or None


class ExerciseBatch(BaseModel):
    """Several exercises saved together, e.g. a whole session."""

    exercises: list[ExerciseEntry] = Field(min_length=1, max_length=50)


Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
# When in the day a medicine is taken: at least one part of the day, each with its time.
DoseTimes = Annotated[dict[Slot, Clock], Field(min_length=1)]


class MedicineCreate(BaseModel):
    """A medicine to track, usually one picked from a prescription in Luna Lexia.

    ``source_key`` names the prescription line it came from, so picking it again
    tracks the same medicine rather than a second copy. ``end_date`` is the last day
    to take it; none means until the doctor reviews it. ``dose_times`` is when in the
    day it is taken; none follows ``dose_schedule``.
    """

    name: str = Field(min_length=1, max_length=120)
    strength: str | None = Field(default=None, max_length=40)
    form: str | None = Field(default=None, max_length=40)
    timing: str | None = Field(default=None, max_length=120)
    dose_schedule: str | None = Field(default=None, max_length=40)
    dose_times: DoseTimes | None = None
    start_date: date | None = None
    end_date: date | None = None
    prescribed_by: str | None = Field(default=None, max_length=120)
    source_document_id: str | None = Field(default=None, max_length=80)
    source_name: str | None = Field(default=None, max_length=300)
    source_key: str | None = Field(default=None, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return SafeText.clean(value, required=True)

    @field_validator("strength", "form", "timing", "dose_schedule", "prescribed_by", "source_name")
    @classmethod
    def clean_text(cls, value: str | None) -> str | None:
        return SafeText.clean(value) or None

    @model_validator(mode="after")
    def dates_in_order(self) -> "MedicineCreate":
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date cannot be after end_date.")
        return self


class MedicineUpdate(BaseModel):
    """Track a medicine or stop tracking it (its log is kept), or change its doses of the day."""

    active: bool | None = None
    dose_times: DoseTimes | None = None


class MedicineDose(BaseModel):
    """Whether a dose of a medicine was taken (true) or missed (false); ``slot`` is which of the day's."""

    taken: bool
    slot: Slot | None = None


class DailyRecommendationsUpsert(BaseModel):
    calories_kcal: int = Field(gt=0, le=10_000)
    protein_g: float = Field(gt=0, le=1_000)
    carbs_g: float = Field(gt=0, le=2_000)
    fat_g: float = Field(gt=0, le=1_000)
    sugars_g: float = Field(ge=0, le=1_000)
    height_cm: float = Field(gt=0, le=300)
    sex: Sex
    birth_date: date | None = None
    weight_kg: float | None = Field(default=None, gt=0, le=1_000)
    goal: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2_000)


class BodyFatTargetUpdate(BaseModel):
    percent: float = Field(gt=3, lt=60)


class BodyProfileUpdate(BaseModel):
    """A partial body-profile change; omitted fields keep their stored values."""

    height_cm: float | None = Field(default=None, gt=0, le=300)
    birth_date: date | None = None
    sex: Sex | None = None
    weight_kg: float | None = Field(default=None, gt=0, le=1_000)

    @field_validator("birth_date")
    @classmethod
    def reject_future_birth_date(cls, value: date | None) -> date | None:
        if value is not None and value > LocalClock.today():
            raise ValueError("date_of_birth cannot be in the future.")
        return value

    @model_validator(mode="after")
    def require_any_field(self) -> "BodyProfileUpdate":
        if all(value is None for value in self.model_dump().values()):
            raise ValueError("Provide at least one body-profile field.")
        return self


class DailyLogUpsert(BaseModel):
    calorie_goal: int | None = Field(default=None, ge=0)
    protein_goal_g: float | None = Field(default=None, ge=0)
    carbs_goal_g: float | None = Field(default=None, ge=0)
    fat_goal_min_g: float | None = Field(default=None, ge=0)
    fat_goal_max_g: float | None = Field(default=None, ge=0)
    added_sugar_goal_g: float | None = Field(default=None, ge=0)
    added_sugar_max_g: float | None = Field(default=None, ge=0)
    reported_calories: int | None = Field(default=None, ge=0)
    reported_protein_g: float | None = Field(default=None, ge=0)
    reported_carbs_g: float | None = Field(default=None, ge=0)
    reported_fat_g: float | None = Field(default=None, ge=0)
    reported_natural_sugar_g: float | None = Field(default=None, ge=0)
    reported_added_sugar_g: float | None = Field(default=None, ge=0)
    activity_notes: str | None = None
    supplement_notes: str | None = None
    daily_notes: str | None = None
    report_caveats: str | None = None


class FoodRename(BaseModel):
    """Rename every entry of one food, optionally within a date range."""

    current_name: str = Field(min_length=1, max_length=200)
    new_name: str = Field(min_length=1, max_length=200)
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("current_name", "new_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return SafeText.clean(value, required=True)

    @model_validator(mode="after")
    def valid_change(self) -> "FoodRename":
        if self.current_name == self.new_name:
            raise ValueError("new_name must differ from current_name.")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError(START_AFTER_END)
        return self


class BulkUpdate(BaseModel):
    """Set the same values on every matching record in an inclusive date range."""

    # The filter that names one thing, and the fields that only make sense for one thing.
    SUBJECT: ClassVar[str | None] = None
    SUBJECT_FIELDS: ClassVar[tuple[str, ...]] = ()
    OTHER_FIELDS: ClassVar[tuple[str, ...]] = ()

    start_date: date
    end_date: date

    @model_validator(mode="after")
    def valid_change(self) -> "BulkUpdate":
        if self.start_date > self.end_date:
            raise ValueError(START_AFTER_END)
        changes = self.changes
        if not changes:
            raise ValueError("Give at least one value to change.")
        needing = [field for field in self.SUBJECT_FIELDS if field in changes]
        if needing and not getattr(self, self.SUBJECT):
            raise ValueError(f"Changing {', '.join(needing)} needs a {self.SUBJECT}.")
        return self

    @property
    def changes(self) -> dict[str, Any]:
        """The columns to set; blank text clears it."""
        fields = {
            field: getattr(self, field)
            for field in (*self.SUBJECT_FIELDS, *self.OTHER_FIELDS)
            if getattr(self, field) is not None
        }
        return {field: None if value == "" else value for field, value in fields.items()}


class FoodBulkUpdate(BulkUpdate):
    """Change food entries, by food and meal."""

    SUBJECT: ClassVar[str] = "food_name"
    SUBJECT_FIELDS: ClassVar[tuple[str, ...]] = (
        "quantity", "calories", "protein_g", "carbs_g", "fat_g", "natural_sugar_g", "added_sugar_g",
    )
    OTHER_FIELDS: ClassVar[tuple[str, ...]] = ("meal_type", "time_label", "notes")

    food_name: str | None = Field(default=None, min_length=1, max_length=200)
    only_meal_type: MealType | None = None
    quantity: str | None = Field(default=None, min_length=1, max_length=300)
    calories: int | None = Field(default=None, ge=0, le=100_000)
    protein_g: float | None = Field(default=None, ge=0, le=10_000)
    carbs_g: float | None = Field(default=None, ge=0, le=10_000)
    fat_g: float | None = Field(default=None, ge=0, le=10_000)
    natural_sugar_g: float | None = Field(default=None, ge=0, le=10_000)
    added_sugar_g: float | None = Field(default=None, ge=0, le=10_000)
    meal_type: MealType | None = None
    time_label: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2_000)

    @field_validator("food_name", "quantity")
    @classmethod
    def clean_required_text(cls, value: str | None) -> str | None:
        return SafeText.clean(value, required=True)

    @field_validator("time_label", "notes")
    @classmethod
    def clean_text(cls, value: str | None) -> str | None:
        return SafeText.clean(value)


class MeasurementBulkUpdate(BulkUpdate):
    """Change body measurements, by metric."""

    SUBJECT: ClassVar[str] = "metric"
    SUBJECT_FIELDS: ClassVar[tuple[str, ...]] = ("value", "unit")
    OTHER_FIELDS: ClassVar[tuple[str, ...]] = ("time_label", "notes")

    metric: str | None = Field(default=None, min_length=1, max_length=100)
    value: float | None = None
    unit: str | None = Field(default=None, min_length=1, max_length=50)
    time_label: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2_000)

    @field_validator("metric")
    @classmethod
    def normalize_metric(cls, value: str | None) -> str | None:
        return SafeText.clean(value, required=True).lower() if value is not None else None

    @field_validator("unit")
    @classmethod
    def normalize_unit(cls, value: str | None) -> str | None:
        return SafeText.clean(value, required=True)

    @field_validator("time_label", "notes")
    @classmethod
    def clean_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class WorkoutBulkUpdate(BulkUpdate):
    """Change the workout days already recorded, whether done or skipped."""

    OTHER_FIELDS: ClassVar[tuple[str, ...]] = ("done", "types", "notes")

    only_done: bool | None = None
    done: bool | None = None
    types: list[WorkoutType] | None = Field(default=None, max_length=12)
    notes: str | None = Field(default=None, max_length=2_000)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str | None) -> str | None:
        return SafeText.clean(value)

    @field_validator("types")
    @classmethod
    def unique_types(cls, value: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(value)) if value is not None else None

    @model_validator(mode="after")
    def types_need_done_days(self) -> "WorkoutBulkUpdate":
        if self.types and not (self.done or (self.done is None and self.only_done)):
            raise ValueError("Setting workout types needs done=true or only_done=true.")
        return self

    @property
    def changes(self) -> dict[str, Any]:
        """A skipped day has no types, so marking days skipped clears them."""
        changes = super().changes
        return {**changes, "types": []} if self.done is False else changes


class ExerciseBulkUpdate(BulkUpdate):
    """Change logged exercises, by name and type."""

    SUBJECT: ClassVar[str] = "exercise"
    SUBJECT_FIELDS: ClassVar[tuple[str, ...]] = ("sets", "reps", "weight_kg", "duration_min")
    OTHER_FIELDS: ClassVar[tuple[str, ...]] = ("type", "notes")

    exercise: str | None = Field(default=None, min_length=1, max_length=120)
    only_type: WorkoutType | None = None
    sets: int | None = Field(default=None, ge=1, le=100)
    reps: int | None = Field(default=None, ge=1, le=1_000)
    weight_kg: float | None = Field(default=None, ge=0, le=1_000)
    duration_min: float | None = Field(default=None, gt=0, le=1_440)
    type: WorkoutType | None = None
    notes: str | None = Field(default=None, max_length=2_000)

    @field_validator("exercise")
    @classmethod
    def clean_exercise(cls, value: str | None) -> str | None:
        return SafeText.clean(value, required=True)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str | None) -> str | None:
        return SafeText.clean(value)


class FoodAliasUpsert(BaseModel):
    """Make another spelling of a food resolve to its canonical name."""

    alias: str = Field(min_length=1, max_length=200)
    canonical_name: str = Field(min_length=1, max_length=200)

    @field_validator("alias", "canonical_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return SafeText.clean(value, required=True)


class FoodVerdictUpsert(BaseModel):
    """An explicit prefer/avoid/neutral rating that replaces the macro rule."""

    food_name: str = Field(min_length=1, max_length=200)
    verdict: VerdictKind
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("food_name", "reason")
    @classmethod
    def clean_text(cls, value: str) -> str:
        return SafeText.clean(value, required=True)


class AnalysisRange(BaseModel):
    """The date range the Monthly Tracking tab shows instead of a calendar month."""

    MAX_DAYS: ClassVar[int] = 366

    start_date: date
    end_date: date

    @model_validator(mode="after")
    def valid_range(self) -> "AnalysisRange":
        if self.start_date > self.end_date:
            raise ValueError(START_AFTER_END)
        if (self.end_date - self.start_date).days + 1 > self.MAX_DAYS:
            raise ValueError(f"The range can cover at most {self.MAX_DAYS} days.")
        return self
