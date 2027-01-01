"""MCP tools that let LLM clients track Luna Vita nutrition and measurements."""

import logging
import re
from datetime import date, timedelta
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, WithJsonSchema

from app.core.clock import LocalClock
from app.core.doses import Slot
from app.core.models import (
    BodyFatTargetUpdate,
    AnalysisRange,
    BodyProfileUpdate,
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
    MedicineCreate,
    MedicineUpdate,
    WaterEntryCreate,
    WaterGoalUpdate,
    WorkoutBatch,
    WorkoutBulkUpdate,
    WorkoutRecord,
    WorkoutType,
)
from app.transport.report_tools import CurrentLogPdfTool
from app.services.application import LunaVitaService

# ChatGPT passes attachments (and images it generated) to parameters listed here
# as {download_url, file_id}.
FILE_PARAMS_META = {"openai/fileParams": ["file"]}

# Read by MCP clients when they connect, before any tool is chosen.
# The food is logged before its image is generated: generating an image can end the
# client's turn, and nothing should wait on it.
SERVER_INSTRUCTIONS = (
    "Every food in Luna Vita shows an image from Luna Visia. When the user reports "
    "food, log it straight away, before generating anything: search Luna Visia for "
    "an image of the food (with exclude_tags=[\"luna vibia\", \"cover art\"]) and pass "
    "its public_url as image_url, or omit image_url when none fits. Use "
    "log_consumed_foods for several foods at once. When a result has an image_hint, "
    "the food has no image in Luna Visia: tell the user it is logged, then generate "
    "an appetizing, realistic photo of the dish, plated, with no text, landscape "
    "with a 3:2 aspect ratio (4.5 x 3, e.g. 1536x1024). Pass it to update_food_image, "
    "which stores it in Luna Visia and shows it on every entry of that food. For "
    "several foods, generate one image per food. If you cannot generate images, call "
    "draw_food_image instead: Luna's own image model draws the dish on this machine. "
    "If your turn ends before an image is set, finish it with update_food_image on the "
    "user's next message, without logging the food again."
)


logger = logging.getLogger(__name__)
LINK = re.compile(r"https?://\S+")


def log_image_failure(tool: str, subject: str, source: dict[str, Any], error: Exception) -> None:
    """Record a failed image call, leaving out links: chat file links are signed."""
    given = [field for field, value in source.items() if value not in (None, "")]
    message = LINK.sub("<link>", str(error))
    logger.warning("%s failed for %r (given: %s): %s: %s", tool, subject, given, type(error).__name__, message)


class FoodImageUpdate(BaseModel):
    """One food's image within a batch."""

    food_name: str
    image_url: str


FoodImageUpdates = Annotated[
    list[FoodImageUpdate],
    WithJsonSchema(
        {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"food_name": {"type": "string"}, "image_url": {"type": "string"}},
                "required": ["food_name", "image_url"],
            },
            "description": (
                "One entry per food: its name and a Luna Visia public_url, a public HTTPS "
                "image URL, or a data URL of an image you generated."
            ),
        }
    ),
]


class FileReference(BaseModel):
    """A client-hosted file, as passed by ChatGPT for file parameters."""

    model_config = ConfigDict(extra="allow")

    download_url: str
    file_id: str | None = None


# Inline (no $ref) so every LLM client can read the parameter shape.
FileInput = Annotated[
    FileReference | None,
    WithJsonSchema(
        {
            "anyOf": [
                {
                    "type": "object",
                    "properties": {
                        "download_url": {"type": "string"},
                        "file_id": {"type": "string"},
                    },
                    "required": ["download_url"],
                },
                {"type": "null"},
            ],
            "description": "An image file from the chat client: one you generated or the user attached.",
        }
    ),
]


class LunaVitaMCPTools:
    """Register Luna Vita's MCP tool surface on a FastMCP server."""

    def __init__(self, server: FastMCP, service: LunaVitaService) -> None:
        self.server = server
        self.service = service
        self._register_food_tools()
        self._register_measurement_tools()
        self._register_day_tools()
        self._register_profile_tools()
        self._register_analysis_tools()
        self._register_workout_tools()
        self._register_water_tools()
        self._register_average_tools()
        self._register_health_report_tools()
        self._register_medicine_tools()

    @staticmethod
    def optional_date(value: str | None) -> date | None:
        return date.fromisoformat(value) if value else None

    @staticmethod
    def update_result(entry: dict[str, Any] | None) -> dict[str, Any]:
        return {"updated": entry is not None, "entry": entry}

    def _register_food_tools(self) -> None:
        server, food = self.server, self.service.food
        optional_date, update_result = self.optional_date, self.update_result

        @server.tool()
        def record_food(
            food_name: str,
            quantity: str,
            calories: int,
            protein_g: float,
            carbs_g: float,
            fat_g: float,
            natural_sugar_g: float,
            added_sugar_g: float,
            image_url: str | None = None,
            meal_type: str = "other",
            consumed_at: str | None = None,
            consumed_date: str | None = None,
            time_label: str | None = None,
            notes: str | None = None,
        ) -> dict[str, Any]:
            """Record a food item after completing its nutrition estimate.

            Food name and quantity are mandatory. When the user omits kcal,
            protein, carbs, fat, natural sugar, or added sugar, infer those values
            from the stated food and complete quantity before calling this tool.
            Name the food the way it has been logged before: call list_food_names
            first and reuse an existing name for the same food (e.g. "Paratha",
            not "parathas" or "Aloo paratha (homemade)"); put brand, preparation,
            or size details in quantity or notes instead. The saved name is
            normalized against earlier entries and food aliases anyway, and the
            returned entry shows the name actually stored.
            Always search Luna Visia for a representative image of the food first
            and pass the public_url it returns as image_url (an immutable
            .../api/public/images/<image-id> URL). If that search finds no suitable
            image, omit image_url: the entry then shows the food's own image (see
            update_food_image), or else the Luna Vita food placeholder, and the
            result carries an image_hint. Then generate an appetizing, realistic
            photo of the dish (plated, no text, landscape 3:2, e.g. 1536x1024) and
            pass it to update_food_image, after telling the user it is logged. Never
            invent a URL or pass a filename-based URL or data URI; a supplied URL is
            checked against Luna Visia and the entry is rejected if it is not found.
            """
            return food.record_with_visia_image(
                FoodEntryCreate(
                    food_name=food_name,
                    quantity=quantity,
                    calories=calories,
                    meal_type=meal_type,
                    protein_g=protein_g,
                    carbs_g=carbs_g,
                    fat_g=fat_g,
                    natural_sugar_g=natural_sugar_g,
                    added_sugar_g=added_sugar_g,
                    image_url=image_url,
                    consumed_at=consumed_at,
                    consumed_date=consumed_date,
                    time_label=time_label,
                    notes=notes,
                )
            )

        @server.tool()
        def log_consumed_food(
            description: str,
            food_name: str,
            quantity: str,
            calories: int,
            protein_g: float,
            carbs_g: float,
            fat_g: float,
            natural_sugar_g: float,
            added_sugar_g: float,
            image_url: str | None = None,
            consumed_at: str | None = None,
            consumed_date: str | None = None,
        ) -> dict[str, Any]:
            """Log food reported conversationally by the user.

            Use this tool when the user says they ate or drank something and wants
            LunaVita to track it, including natural statements such as "I had 4
            parathas of 40 g each right now". Food name and quantity are mandatory.
            Infer kcal, protein, carbs, fat, natural sugar, and added sugar for the
            complete stated quantity before calling the tool.
            Name the food the way it has been logged before: call list_food_names
            first and reuse an existing name for the same food (e.g. "Paratha",
            not "parathas" or "Aloo paratha (homemade)"); put brand, preparation,
            or size details in quantity or notes instead. The saved name is
            normalized against earlier entries and food aliases anyway, and the
            returned entry shows the name actually stored.
            Always search Luna Visia for a representative image of the food first
            and pass the public_url it returns as image_url (an immutable
            .../api/public/images/<image-id> URL). If that search finds no suitable
            image, omit image_url: the entry then shows the food's own image (see
            update_food_image), or else the Luna Vita food placeholder, and the
            result carries an image_hint. Then generate an appetizing, realistic
            photo of the dish (plated, no text, landscape 3:2, e.g. 1536x1024) and
            pass it to update_food_image, after telling the user it is logged. Never
            invent a URL or pass a filename-based URL or data URI; a supplied URL is
            checked against Luna Visia and the entry is rejected if it is not found.
            Use the current date/time when the user says "now"; otherwise preserve
            the stated time.
            """
            return food.log_consumed(
                description,
                FoodEntryCreate(
                    food_name=food_name,
                    quantity=quantity,
                    calories=calories,
                    protein_g=protein_g,
                    carbs_g=carbs_g,
                    fat_g=fat_g,
                    natural_sugar_g=natural_sugar_g,
                    added_sugar_g=added_sugar_g,
                    image_url=image_url,
                    consumed_at=consumed_at,
                    consumed_date=consumed_date,
                ),
            )

        @server.tool()
        def log_consumed_foods(description: str, foods: list[dict]) -> dict[str, Any]:
            """Log up to 50 foods the user reported in one message, e.g. a whole meal or day.

            ``description`` is the user's message. Each item takes log_consumed_food's
            fields: {"food_name", "quantity", "calories", "protein_g", "carbs_g",
            "fat_g", "natural_sugar_g", "added_sugar_g"}, plus optional "image_url",
            "meal_type", "consumed_at", "consumed_date", and "time_label". Estimate
            each food's nutrition for its complete quantity, reuse names from
            list_food_names, and search Luna Visia for each food's image first, as
            log_consumed_food describes.
            Each item saves on its own: successes are under "saved" and per-item
            errors under "failed" (with its index). "foods_needing_images" lists
            the foods with no image in Luna Visia, once each. Tell the user they
            are logged, then generate one appetizing, realistic photo per food
            (plated, no text, landscape 3:2, e.g. 1536x1024) and pass each to
            update_food_image.
            """
            return food.log_consumed_many(description, foods)

        @server.tool()
        def get_food_log(
            start_date: str | None = None,
            end_date: str | None = None,
            limit: int = 100,
        ) -> list[dict[str, Any]]:
            """List food entries within an optional inclusive YYYY-MM-DD range."""
            return food.list(optional_date(start_date), optional_date(end_date), limit)

        @server.tool()
        def update_food(
            entry_id: int,
            food_name: str,
            quantity: str,
            calories: int,
            protein_g: float,
            carbs_g: float,
            fat_g: float,
            natural_sugar_g: float,
            added_sugar_g: float,
            image_url: str | None,
            meal_type: str = "other",
            consumed_at: str | None = None,
            consumed_date: str | None = None,
            time_label: str | None = None,
            notes: str | None = None,
        ) -> dict[str, Any]:
            """Update an existing food entry by its id.

            To change what a food is called across entries, use rename_food rather
            than updating entries one by one.
            """
            entry = FoodEntryCreate(
                food_name=food_name,
                quantity=quantity,
                calories=calories,
                meal_type=meal_type,
                protein_g=protein_g,
                carbs_g=carbs_g,
                fat_g=fat_g,
                natural_sugar_g=natural_sugar_g,
                added_sugar_g=added_sugar_g,
                image_url=image_url,
                consumed_at=consumed_at,
                consumed_date=consumed_date,
                time_label=time_label,
                notes=notes,
            )
            return update_result(food.update(entry_id, entry))

        @server.tool()
        def set_food_image(
            entry_id: int, image_url: str | None = None
        ) -> dict[str, Any]:
            """Set or replace a food entry's image with a Luna Visia image.

            Always search Luna Visia for a representative image of the food first
            and pass the public_url it returns (an immutable
            .../api/public/images/<image-id> URL); it is checked against Luna
            Visia, tagged "luna vita" there, and rejected if not found or if it is
            Luna Vibia cover art (tagged "luna vibia" or "cover art"), which shows
            a song title. Search with exclude_tags=["luna vibia", "cover art"]. If
            no image fits, omit image_url to use the Luna Vita food placeholder
            stored in Luna Visia. To change the image of a food on all its
            entries, use update_food_image instead.
            """
            return update_result(food.set_image(entry_id, image_url))

        @server.tool(meta=FILE_PARAMS_META)
        async def update_food_image(
            food_name: str,
            file: FileInput = None,
            image_url: str | None = None,
            content_base64: str | None = None,
        ) -> dict[str, Any]:
            """Give a food one image, shown on all its entries and every one logged later.

            Use this when the user asks to generate, add, or change a food's image,
            or when a logged entry returns an image_hint. In one call the image is
            stored in Luna Visia (captioned, tagged "food" and "luna vita") and linked to the food
            under every spelling and alias; nothing is linked if storing fails.

            If you can generate images, first create an appetizing, realistic photo
            of the dish (plated, no text), landscape with a 3:2 aspect ratio
            (4.5 x 3, e.g. 1536x1024), then pass exactly one of:
            - file: the image you generated or the user attached (ChatGPT supplies it).
            - image_url: a public HTTPS image URL, or an image data URL.
            - content_base64: Base64 image bytes; only practical for small images.
            If you cannot generate images, call draw_food_image to have Luna's own
            image model draw it, or search Luna Visia instead (with
            exclude_tags=["luna vibia", "cover art"]: Luna Vibia covers carry song
            titles and are refused) and pass the public_url it returns as
            image_url. Retrying with the same image is safe. For many foods at
            once use update_food_images.
            If passing a file fails, give it to Luna Visia's upload_image instead,
            then call this with the public_url it returns as image_url.
            """
            source = {
                "file": file.model_dump() if file else None,
                "image_url": image_url,
                "content_base64": content_base64,
            }
            try:
                return await anyio.to_thread.run_sync(food.update_image, food_name, source)
            except Exception as error:
                log_image_failure("update_food_image", food_name, source, error)
                raise

        @server.tool()
        async def update_food_images(images: FoodImageUpdates) -> dict[str, Any]:
            """Give up to 50 foods their image at once, each shown on all that food's entries.

            Each entry is a food name and an image_url: a Luna Visia public_url
            (linked and tagged "luna vita"), or a public HTTPS image or a data URL
            of an image you generated, stored in Visia as update_food_image does.
            Generated images are 3:2 photos of the dish, as update_food_image
            describes. Luna Vibia cover art is refused.
            Entries are independent: successes are listed under "updated" and
            per-food errors under "failed". Find the foods with search_food_images.
            """
            pairs = [(image.food_name, image.image_url) for image in images]
            return await anyio.to_thread.run_sync(food.update_images, pairs)

        @server.tool()
        async def draw_food_image(food_name: str, details: str = "") -> dict[str, Any]:
            """Have Luna's own image model (on Luna Sentia, this machine's GPU) draw a food's image.

            Use it when the user asks for a food's image to be drawn locally, or when
            a food needs an image and you cannot generate images yourself. details
            optionally describes the dish ("with raita, on a steel plate"). It draws
            in the background, in one to four minutes; once drawn, the image is stored
            in Luna Visia and shown on every entry of the food, as update_food_image
            does. Tell the user it is being drawn; get_food_image_drawing says how it
            is going. Asking again while one is drawing returns that drawing.
            """
            return await anyio.to_thread.run_sync(food.draw_image, food_name, details)

        @server.tool()
        def get_food_image_drawing(drawing_id: str) -> dict[str, Any]:
            """How a draw_food_image drawing is going: queued, reading, drawing, storing,
            done (with the stored image under result) or failed (with error)."""
            return food.drawing(drawing_id)

        @server.tool()
        def search_food_images(
            query: str | None = None,
            image: Literal["any", "own", "none"] = "any",
            image_url: str | None = None,
        ) -> dict[str, Any]:
            """Find foods by their image, to review or fix food images in bulk.

            - query: part of the food's name or one of its aliases.
            - image: "own" (the food has its own image), "none" (it shows the
              placeholder or an entry photo), or "any".
            - image_url: a Luna Visia public_url; lists the foods using that image.
            Each result has the canonical food_name, its entry count, image_url,
            and image kind; image_counts counts the matches by kind. Fix many at
            once with update_food_images.
            """
            return food.search_images(query, image, image_url)

        @server.tool()
        def remove_food(
            entry_id: int, expected_date: str | None = None
        ) -> dict[str, Any]:
            """Remove food by id, optionally requiring an expected YYYY-MM-DD date."""
            return {
                "deleted": food.remove(entry_id, optional_date(expected_date)),
                "entry_id": entry_id,
            }

        @server.tool()
        def get_daily_nutrition_summary(day: str) -> dict[str, Any]:
            """Return kcal and macronutrient totals for a YYYY-MM-DD date."""
            return food.totals(date.fromisoformat(day))

    def _register_measurement_tools(self) -> None:
        server, measurements = self.server, self.service.measurements
        update_result = self.update_result

        @server.tool()
        def record_health_measurement(
            metric: str,
            value: float,
            unit: str,
            measured_at: str | None = None,
            time_label: str | None = None,
            notes: str | None = None,
        ) -> dict[str, Any]:
            """Record a health measurement such as weight, BMI, BMR, or water ratio."""
            return measurements.record(
                HealthMeasurementCreate(
                    metric=metric,
                    value=value,
                    unit=unit,
                    measured_at=measured_at,
                    time_label=time_label,
                    notes=notes,
                )
            )

        @server.tool()
        def get_health_measurements(
            metric: str | None = None, limit: int = 100
        ) -> list[dict[str, Any]]:
            """List recent health measurements, optionally filtered by metric."""
            return measurements.list(metric, limit)

        body = self.service.body

        @server.tool()
        def get_body_composition(
            start_date: str | None = None, end_date: str | None = None
        ) -> dict[str, Any]:
            """Get weight (kg) and body fat % for every weigh-in between two YYYY-MM-DD dates (inclusive; defaults to the last 30 days), plus the body fat % target.

            Body fat uses recorded values when present; otherwise it is estimated
            from that weigh-in's total body water and flagged "estimated": true.
            "body_fat_estimate_method" explains the estimate and its accuracy.
            """
            end = date.fromisoformat(end_date) if end_date else LocalClock.today()
            start = (
                date.fromisoformat(start_date)
                if start_date
                else end - timedelta(days=29)
            )
            return body.series(start, end)

        @server.tool()
        def set_body_fat_target(percent: float) -> dict[str, Any]:
            """Set the body fat % target shown as the target line on the monthly body chart."""
            return body.set_fat_target(BodyFatTargetUpdate(percent=percent).percent)

        @server.tool()
        def update_health_measurement(
            entry_id: int,
            metric: str,
            value: float,
            unit: str,
            measured_at: str | None = None,
            time_label: str | None = None,
            notes: str | None = None,
        ) -> dict[str, Any]:
            """Replace an entire body-measurement entry by its database id."""
            entry = HealthMeasurementCreate(
                metric=metric,
                value=value,
                unit=unit,
                measured_at=measured_at,
                time_label=time_label,
                notes=notes,
            )
            return update_result(measurements.update(entry_id, entry))

        @server.tool()
        def update_health_measurements(
            start_date: str,
            end_date: str,
            metric: str | None = None,
            value: float | None = None,
            unit: str | None = None,
            time_label: str | None = None,
            notes: str | None = None,
            dry_run: bool = False,
        ) -> dict[str, Any]:
            """Set the same values on every matching body measurement in an inclusive date range.

            This includes weight and body fat, so the body chart follows. metric
            narrows to one metric; without it every measurement in the range matches.
            Only the values given change. A blank time_label or notes clears it. value
            and unit need a metric. The old values cannot be recovered, so first call
            with dry_run=true, which changes nothing and returns the match count and
            up to 50 entries' current values, and confirm with the user.
            """
            return measurements.update_many(
                MeasurementBulkUpdate(
                    start_date=start_date,
                    end_date=end_date,
                    metric=metric,
                    value=value,
                    unit=unit,
                    time_label=time_label,
                    notes=notes,
                ),
                dry_run,
            )

        @server.tool()
        def remove_health_measurement(entry_id: int) -> dict[str, Any]:
            """Remove an entire body-measurement entry by its database id."""
            return {"deleted": measurements.remove(entry_id), "entry_id": entry_id}

    def _register_day_tools(self) -> None:
        server, days = self.server, self.service.days
        current_log_pdf = CurrentLogPdfTool(self.service.reports)

        @server.tool()
        def get_current_log_pdf():
            """Generate and return today's complete Luna Vita log as a PDF.

            The current day is determined in the Asia/Kolkata timezone. The PDF is
            generated from the latest saved food, context, and measurement data and
            returned as an embedded application/pdf resource.
            """
            return current_log_pdf.generate()

        @server.tool()
        def get_day_context(day: str) -> dict[str, Any]:
            """Get goals, reported totals, activity, supplements, and daily notes."""
            return days.get(date.fromisoformat(day))

        @server.tool()
        def save_day_context(day: str, context: dict) -> dict[str, Any]:
            """Save goals, reported totals, activity, supplements, and daily notes."""
            return days.save(
                date.fromisoformat(day), DailyLogUpsert.model_validate(context)
            )

    def _register_profile_tools(self) -> None:
        server, profile = self.server, self.service.profile

        @server.tool()
        def update_daily_recommendations(
            calories_kcal: int,
            protein_g: float,
            carbs_g: float,
            fat_g: float,
            sugars_g: float,
            height_cm: float,
            sex: str,
            birth_date: str | None = None,
            weight_kg: float | None = None,
            goal: str | None = None,
            notes: str | None = None,
        ) -> dict[str, Any]:
            """Replace the current daily nutrition recommendations and body profile.

            Calories are in kcal. Protein, carbohydrates, fat, and sugars are in
            grams. Treat sugars_g as the daily free/added-sugar ceiling rather than
            a limit on intrinsic sugars in whole fruit or unsweetened dairy.
            """
            entry = DailyRecommendationsUpsert(
                calories_kcal=calories_kcal,
                protein_g=protein_g,
                carbs_g=carbs_g,
                fat_g=fat_g,
                sugars_g=sugars_g,
                height_cm=height_cm,
                sex=sex,
                birth_date=birth_date,
                weight_kg=weight_kg,
                goal=goal,
                notes=notes,
            )
            return profile.replace(entry)

        @server.tool()
        def get_daily_recommendations() -> dict[str, Any] | None:
            """Return the current daily nutrition recommendations and body profile."""
            return profile.get()

        @server.tool()
        def update_body_profile(
            height_cm: float | None = None,
            date_of_birth: str | None = None,
            sex: str | None = None,
            weight_kg: float | None = None,
        ) -> dict[str, Any]:
            """Update any supplied body-profile fields while preserving the rest.

            Store date_of_birth as YYYY-MM-DD. Age is calculated dynamically from
            that date, so it automatically changes on the person's birthday.
            """
            entry = BodyProfileUpdate(
                height_cm=height_cm,
                birth_date=date_of_birth or None,
                sex=sex,
                weight_kg=weight_kg,
            )
            return profile.update_body(entry)

    def _register_analysis_tools(self) -> None:
        server, analysis = self.server, self.service.analysis
        optional_date = self.optional_date

        @server.tool()
        def get_food_analysis(
            start_date: str | None = None, end_date: str | None = None
        ) -> dict[str, Any]:
            """Return Luna Vita's food analysis for the Monthly Tracking tab.

            With no dates, returns exactly what the tab currently shows: the saved
            range from set_monthly_range, or the current calendar month. With both
            YYYY-MM-DD dates that range is analysed; with one date, that date's
            calendar month. Neither changes what the tab shows. The result lists
            every food with its count, days eaten, macro totals, calorie shares,
            and verdict (source "rule" or "override"), plus top contributors per
            nutrient, the prefer/avoid lists, and range_source ("saved", "month",
            or "requested"). Call this before renaming foods or changing verdicts.
            """
            if start_date or end_date:
                return analysis.analyze(
                    optional_date(start_date), optional_date(end_date)
                )
            return analysis.analyze_displayed()

        @server.tool()
        def set_monthly_range(start_date: str, end_date: str) -> dict[str, Any]:
            """Choose the inclusive YYYY-MM-DD date range the Monthly tab shows.

            Use this when the user wants the Monthly Tracking view to cover a
            specific period, such as "the last 3 days", "1-15 October", or "since I
            started tracking". The range stays until reset_monthly_range is called
            and can cover at most 366 days. Resolve relative phrases to dates in
            the Asia/Kolkata timezone. Returns the range now shown.
            """
            return analysis.set_range(
                AnalysisRange(start_date=start_date, end_date=end_date)
            )

        @server.tool()
        def reset_monthly_range() -> dict[str, Any]:
            """Return the Monthly tab to the calendar month of the selected date."""
            return analysis.reset_range()

        @server.tool()
        def get_monthly_range() -> dict[str, Any]:
            """Report the date range the Monthly tab shows and whether it was saved."""
            return analysis.range_status()

        @server.tool()
        def rename_food(
            current_name: str,
            new_name: str,
            start_date: str | None = None,
            end_date: str | None = None,
        ) -> dict[str, Any]:
            """Rename every food entry matching current_name, optionally within dates.

            Matching ignores case, punctuation, spacing, and a trailing plural "s",
            so "parathas" also matches "Paratha". Use this to fix a misspelling or
            to merge duplicates (for example rename "ON Gold Standard Whey" to
            "Whey protein"). Entries already aliased to current_name are renamed
            too. Counts, macro totals, top contributors, and rule-based verdicts
            are derived from the entries, so they update automatically. A verdict
            override moves to the new name once no entry uses the old one. Without
            dates the old name also becomes an alias of the new one, so later logs
            under the old name are saved as the new name (alias_recorded). Returns
            the number renamed and the merged food's new summary.
            """
            return analysis.rename(
                FoodRename(
                    current_name=current_name,
                    new_name=new_name,
                    start_date=optional_date(start_date),
                    end_date=optional_date(end_date),
                )
            )

        @server.tool()
        def update_food_entries(
            start_date: str,
            end_date: str,
            food_name: str | None = None,
            only_meal_type: str | None = None,
            quantity: str | None = None,
            calories: int | None = None,
            protein_g: float | None = None,
            carbs_g: float | None = None,
            fat_g: float | None = None,
            natural_sugar_g: float | None = None,
            added_sugar_g: float | None = None,
            meal_type: str | None = None,
            time_label: str | None = None,
            notes: str | None = None,
            dry_run: bool = False,
        ) -> dict[str, Any]:
            """Set the same values on every matching food entry in an inclusive date range.

            food_name matches every spelling of a food, as rename_food does, and
            only_meal_type narrows to one meal; without them every entry in the range
            matches. Only the values given change. A blank time_label or notes clears
            it. Quantity and nutrition need a food_name, because they describe one
            food. The old values cannot be recovered, so first call with dry_run=true,
            which changes nothing and returns the match count and up to 50 entries'
            current values, and confirm with the user. To change a food's name use
            rename_food, and for its image use update_food_image.
            """
            return analysis.update_entries(
                FoodBulkUpdate(
                    start_date=start_date,
                    end_date=end_date,
                    food_name=food_name,
                    only_meal_type=only_meal_type,
                    quantity=quantity,
                    calories=calories,
                    protein_g=protein_g,
                    carbs_g=carbs_g,
                    fat_g=fat_g,
                    natural_sugar_g=natural_sugar_g,
                    added_sugar_g=added_sugar_g,
                    meal_type=meal_type,
                    time_label=time_label,
                    notes=notes,
                ),
                dry_run,
            )

        @server.tool()
        def list_food_names(query: str | None = None) -> list[dict[str, Any]]:
            """List the canonical food names already in use, most logged first.

            This is the canonical-food registry. Each item has the name, its entry
            count, and the aliases (other spellings or merged names) that resolve
            to it. query filters by a case-insensitive substring of the name or an
            alias. Call this before logging food so a food keeps one consistent
            name; use suggest_duplicate_foods to find near-duplicates to merge.
            """
            return analysis.list_food_names(query)

        @server.tool()
        def resolve_food_name(name: str) -> dict[str, Any]:
            """Show the canonical name a food logged as name would be saved under.

            source is "alias" (a registered alias), "existing" (a spelling variant
            of a food already logged), or "new" (no match; saved as given). Also
            returns the canonical food's entry count and aliases. Use it when
            unsure whether a food was logged before; it changes nothing.
            """
            return analysis.resolve_food_name(name)

        @server.tool()
        def suggest_duplicate_foods(limit: int = 20) -> list[dict[str, Any]]:
            """Suggest canonical foods that look like duplicates of each other.

            Each pair names the food to keep (the more logged one), the one to
            merge, a 0-1 similarity, and the reason: "similar spelling" (likely a
            typo, e.g. "Chiken breast") or "one name contains the other" (e.g.
            "Whey" and "Whey protein", which may also be genuinely different
            foods such as "Paratha" and "Aloo paratha"). Nothing is merged: confirm
            with the user, then call rename_food(merge, keep) to rewrite the
            entries and register the alias, or set_food_alias to merge without
            rewriting them.
            """
            return analysis.suggest_duplicates(limit)

        @server.tool()
        def set_food_alias(alias: str, canonical_name: str) -> dict[str, Any]:
            """Make another name for a food resolve to its canonical name.

            Future entries logged as alias are saved as canonical_name, and the
            Monthly Tracking analysis counts existing alias entries under
            canonical_name without changing them (use rename_food to rewrite
            them). Matching ignores case, punctuation, and a trailing plural "s".
            Aliases that pointed at alias move to canonical_name, and alias's
            verdict override moves too unless canonical_name already has one.
            """
            return analysis.set_alias(
                FoodAliasUpsert(alias=alias, canonical_name=canonical_name)
            )

        @server.tool()
        def remove_food_alias(alias: str) -> dict[str, Any]:
            """Stop alias resolving to another food, so it shows as its own food again."""
            return {"removed": analysis.remove_alias(alias), "alias": alias}

        @server.tool()
        def set_food_verdict(
            food_name: str, verdict: str, reason: str
        ) -> dict[str, Any]:
            """Set a food's Food choices verdict, replacing the macro-based rating.

            verdict is "prefer", "avoid", or "neutral" ("neutral" removes it from
            both lists). reason is the short explanation shown in the UI, for
            example "Homemade, so far less oil than the macros suggest". The
            override applies to every period and to all spellings and aliases of
            the name.
            """
            return analysis.set_verdict(
                FoodVerdictUpsert(food_name=food_name, verdict=verdict, reason=reason)
            )

        @server.tool()
        def clear_food_verdict(food_name: str) -> dict[str, Any]:
            """Remove a verdict override so the food is rated by its macros again."""
            return {
                "cleared": analysis.clear_verdict(food_name),
                "food_name": food_name,
            }

        @server.tool()
        def list_food_verdicts() -> list[dict[str, Any]]:
            """List every verdict override with its food name, verdict, and reason."""
            return analysis.list_verdicts()

    def _register_average_tools(self) -> None:
        server, averages, optional_date = self.server, self.service.averages, self.optional_date

        @server.tool()
        def get_running_averages(
            windows: list[int] | None = None, end_date: str | None = None
        ) -> dict[str, Any]:
            """Get running averages of daily macros, weight, and body fat % in one call.

            For each window length in days (default 7, 14, and 30) ending on
            end_date (YYYY-MM-DD, default today in Asia/Kolkata), returns:
            macros (calories, protein_g, carbs_g, fat_g, natural_sugar_g,
            added_sugar_g) averaged per logged day, with the daily target,
            percent_of_target, and logged_days; weight_kg and body_fat_percent
            with their average, measured_days, first and latest values; and for
            every value the change from the same-length window just before it.
            Today is left out of macro averages while it is still being logged.
            Use this for questions like "how am I trending this week?".
            """
            return averages.summary(windows or [7, 14, 30], optional_date(end_date))

        @server.tool()
        def get_running_average_series(
            window_days: int = 7, start_date: str | None = None, end_date: str | None = None
        ) -> dict[str, Any]:
            """Get the trailing running average for every day in a date range.

            Each day carries the average of the window_days days ending on it
            (default 7) for every macro, weight_kg, and body_fat_percent, plus how
            many days were logged in that window. Dates are YYYY-MM-DD; end_date
            defaults to today and start_date to 29 days before end_date (at most
            366 days). Use this to chart or describe how the smoothed trend moved.
            """
            end = optional_date(end_date) or LocalClock.today()
            start = optional_date(start_date) or end - timedelta(days=29)
            return averages.series(window_days, start, end)

    def _register_water_tools(self) -> None:
        server, water = self.server, self.service.water
        optional_date = self.optional_date

        @server.tool()
        def log_water(
            amount_ml: int, day: str | None = None, drank_at: str | None = None, notes: str | None = None
        ) -> dict[str, Any]:
            """Log water the user drank, in millilitres: a glass is about 250 ml, a bottle 500 to 1000 ml.

            day is YYYY-MM-DD (default today); drank_at is an ISO time on that day when known (default
            now for today). Returns the saved entry with the day's total, goal, and what is left.
            """
            return water.record(WaterEntryCreate(
                amount_ml=amount_ml, drank_on=optional_date(day), drank_at=drank_at, notes=notes
            ))

        @server.tool()
        def get_water_intake(day: str | None = None) -> dict[str, Any]:
            """One day's water: every drink, the total in ml, the daily goal, and what is left (default today)."""
            return water.day(optional_date(day) or LocalClock.today())

        @server.tool()
        def get_water_history(start_date: str | None = None, end_date: str | None = None) -> dict[str, Any]:
            """Each day's water total between two YYYY-MM-DD dates (inclusive; defaults to the last 30 days),
            with the goal, how many days reached it, and the average on days that were logged."""
            return water.history(optional_date(start_date), optional_date(end_date))

        @server.tool()
        def set_water_goal(goal_ml: int) -> dict[str, Any]:
            """Set the daily water goal in millilitres (500 to 10000; 3000 until set)."""
            return water.set_goal(WaterGoalUpdate(goal_ml=goal_ml).goal_ml)

        @server.tool()
        def delete_water_entry(entry_id: int) -> dict[str, Any]:
            """Delete one logged drink by its id, from get_water_intake."""
            if not water.remove(entry_id):
                raise ValueError(f"No water entry has id {entry_id}.")
            return {"deleted": entry_id}

    def _register_workout_tools(self) -> None:
        server, tracker = self.server, self.service.workouts
        update_result = self.update_result

        @server.tool()
        def record_workout(
            done: bool,
            day: str | None = None,
            notes: str | None = None,
            types: list[WorkoutType] | None = None,
        ) -> dict[str, Any]:
            """Record whether the user worked out on a YYYY-MM-DD day (default today).

            done is true when the workout was done and false when it was skipped.
            types lists what a done workout trained, any of legs, back, chest,
            shoulders, biceps, triceps, forearms, core, cardio,
            upper_body, lower_body, full_body (e.g. ["back",
            "biceps"]); a skipped day has none. Recording a day again replaces
            its earlier record, types and notes included. The UI shows each
            record as a marker on the workout calendar, with an icon per type.
            Resolve relative days in the Asia/Kolkata timezone.
            """
            workout_day = date.fromisoformat(day) if day else LocalClock.today()
            return tracker.record(
                workout_day, WorkoutRecord(done=done, notes=notes, types=types or [])
            )

        @server.tool()
        def record_workouts(workouts: list[dict]) -> list[dict[str, Any]]:
            """Record several days' workouts at once, e.g. backfilling a week.

            Each item is {"day": "YYYY-MM-DD", "done": true|false, "notes": optional,
            "types": optional list of workout types as in record_workout}.
            Every day may appear once; existing records for those days are
            replaced. All days save together or none do.
            """
            return tracker.record_many(WorkoutBatch(workouts=workouts))

        @server.tool()
        def get_workout_summary(
            start_date: str | None = None, end_date: str | None = None
        ) -> dict[str, Any]:
            """Summarise workouts between two YYYY-MM-DD dates (inclusive; defaults to the last 30 days).

            Returns done, skipped, and unrecorded day counts, done_rate (done
            share of recorded days, null when nothing is recorded),
            current_streak (consecutive done days ending at end_date; an
            unrecorded end_date does not break it), longest_streak, type_counts
            (done days per workout type, most trained first), and every record
            in the range.
            """
            end = date.fromisoformat(end_date) if end_date else LocalClock.today()
            start = (
                date.fromisoformat(start_date)
                if start_date
                else end - timedelta(days=29)
            )
            return tracker.summary(start, end)

        @server.tool()
        def get_workouts(
            start_date: str | None = None, end_date: str | None = None
        ) -> list[dict[str, Any]]:
            """List workout records between two YYYY-MM-DD dates (inclusive; defaults to the last 30 days).

            Days without a record are omitted; they are neither done nor skipped.
            """
            end = date.fromisoformat(end_date) if end_date else LocalClock.today()
            start = (
                date.fromisoformat(start_date)
                if start_date
                else end - timedelta(days=29)
            )
            return tracker.list(start, end)

        @server.tool()
        def update_workouts(
            start_date: str,
            end_date: str,
            only_done: bool | None = None,
            done: bool | None = None,
            types: list[WorkoutType] | None = None,
            notes: str | None = None,
            dry_run: bool = False,
        ) -> dict[str, Any]:
            """Set the same values on every workout day already recorded in an inclusive date range.

            Unrecorded days stay unrecorded; use record_workouts to add them. only_done
            narrows to done (true) or skipped (false) days. Only the values given
            change. types replaces each day's types, and needs done=true or
            only_done=true; an empty list clears them. done=false also clears types.
            A blank notes clears it. Logged exercises are not changed. The old values
            cannot be recovered, so first call with dry_run=true, which changes nothing
            and returns the match count and up to 50 days' current values, and confirm
            with the user.
            """
            return tracker.update_many(
                WorkoutBulkUpdate(
                    start_date=start_date,
                    end_date=end_date,
                    only_done=only_done,
                    done=done,
                    types=types,
                    notes=notes,
                ),
                dry_run,
            )

        @server.tool()
        def remove_workout(day: str) -> dict[str, Any]:
            """Remove a YYYY-MM-DD day's workout record so it shows as unrecorded.

            Exercises logged on that day are kept; remove them with remove_workout_exercise.
            """
            return {"deleted": tracker.remove(date.fromisoformat(day)), "day": day}

        @server.tool()
        def add_workout_exercises(exercises: list[dict]) -> dict[str, Any]:
            """Log the exercises of a workout session, up to 50 at once.

            Each item is {"day": "YYYY-MM-DD", "exercise": "Barbell squat",
            "type": optional workout type as in record_workout, "sets": optional
            int, "reps": optional int (per set), "weight_kg": optional number,
            "duration_min": optional number (for cardio), "notes": optional}.
            Logging an exercise marks its day done and adds its type to the
            day's workout types, keeping existing types and notes. All
            exercises save together or none do. Returns the stored exercises
            with their ids and the updated workout days.
            """
            return tracker.add_exercises(ExerciseBatch(exercises=exercises))

        @server.tool()
        def get_workout_exercises(
            start_date: str | None = None, end_date: str | None = None
        ) -> list[dict[str, Any]]:
            """List logged exercises between two YYYY-MM-DD dates (inclusive; defaults to today).

            Each has its id, workout_date, exercise, type, sets, reps,
            weight_kg, duration_min, and notes, ordered by day then entry.
            """
            end = date.fromisoformat(end_date) if end_date else LocalClock.today()
            start = date.fromisoformat(start_date) if start_date else end
            return tracker.list_exercises(start, end)

        @server.tool()
        def update_workout_exercise(entry_id: int, exercise: dict) -> dict[str, Any]:
            """Replace one logged exercise, found by its id from get_workout_exercises.

            exercise has the same fields as an add_workout_exercises item and
            replaces every field; omitted optional fields are cleared. The
            day is marked done with the exercise's type added.
            """
            return update_result(tracker.update_exercise(entry_id, ExerciseEntry(**exercise)))

        @server.tool()
        def update_workout_exercises(
            start_date: str,
            end_date: str,
            exercise: str | None = None,
            only_type: WorkoutType | None = None,
            sets: int | None = None,
            reps: int | None = None,
            weight_kg: float | None = None,
            duration_min: float | None = None,
            type: WorkoutType | None = None,
            notes: str | None = None,
            dry_run: bool = False,
        ) -> dict[str, Any]:
            """Set the same values on every matching logged exercise in an inclusive date range.

            exercise matches its name ignoring case, punctuation, and a trailing plural
            "s", and only_type narrows to one workout type; without them every exercise
            in the range matches. Only the values given change. A blank notes clears it.
            sets, reps, weight_kg, and duration_min need an exercise. A new type marks
            each affected day done and joins its types, keeping the ones already there.
            The old values cannot be recovered, so first call with dry_run=true, which
            changes nothing and returns the match count and up to 50 exercises' current
            values, and confirm with the user.
            """
            return tracker.update_exercises(
                ExerciseBulkUpdate(
                    start_date=start_date,
                    end_date=end_date,
                    exercise=exercise,
                    only_type=only_type,
                    sets=sets,
                    reps=reps,
                    weight_kg=weight_kg,
                    duration_min=duration_min,
                    type=type,
                    notes=notes,
                ),
                dry_run,
            )

        @server.tool()
        def remove_workout_exercise(entry_id: int) -> dict[str, Any]:
            """Delete one logged exercise by its id; the day's done status and types are unchanged."""
            return {"deleted": tracker.remove_exercise(entry_id), "entry_id": entry_id}

    def _register_health_report_tools(self) -> None:
        server, reports = self.server, self.service.health_reports
        if reports is None:
            return

        @server.tool()
        def get_health_reports(
            test_name: str | None = None, only_out_of_range: bool = False, limit: int = 3
        ) -> dict[str, Any]:
            """Read the user's lab test reports (blood tests, full-body check-ups) from Luna Lexia.

            Returns up to ``limit`` reports, newest first, each with its lab, collection
            date, package, review_flags, and results: panel, test_name, value or
            value_text, unit, reference_range, status (low, high, abnormal, normal, or
            unknown), about (what the test measures, from Luna Lexia, or null), and
            history, the test's earlier dated values. test_name keeps only
            matching tests (case and punctuation ignored, e.g. "ldl" or "hba1c");
            only_out_of_range keeps only low, high, and abnormal results. Results come from
            Lexia's reading of each PDF: treat a report with review_flags as unconfirmed,
            and do not give medical advice beyond what the report and its ranges say.
            The user adds reports by uploading the PDF to Luna Lexia.
            """
            found = reports.reports(test_name, only_out_of_range)
            limit = min(max(limit, 1), 20)
            return {"reports": found["reports"][:limit], "count": found["count"]}

        @server.tool()
        def get_lab_test_trend(test_name: str) -> dict[str, Any]:
            """One lab test's values across all of the user's health reports, oldest first.

            Matches test_name ignoring case and punctuation, the exact name first, else
            the shortest name containing it ("cholesterol" picks "Cholesterol - Total";
            other_matches lists the rest). about says what the test measures. Each point
            has its date, value, unit, and status; points from an earlier value a report
            printed have no document_id.
            """
            return reports.trend(test_name)

    def _register_medicine_tools(self) -> None:
        server, medicines = self.server, self.service.medicines
        if medicines is None:
            return

        @server.tool()
        def list_medicines() -> dict[str, Any]:
            """List the medicines the user tracks, and every medicine prescribed in their consultations in Luna Lexia.

            tracked: id, name, strength, form, timing (e.g. "at bed time"), dose_schedule (morning-noon-evening-night,
            e.g. "1-1-0-1"), dose_times (its doses of the day, each with its time: {"morning": "08:00", "noon": "14:00",
            "night": "22:00"}), start_date, end_date (null: until the doctor's review), prescribed_by, and active (false: no longer tracked; its log is kept). prescribed: each medicine
            from a prescription, with source_key (pass it to track_prescribed_medicine), tracked_id (its id when
            tracked), and ended (its course is over). lexia_error says why prescriptions are missing, if they are.
            """
            return medicines.overview(LocalClock.today())

        @server.tool()
        def track_prescribed_medicine(source_key: str) -> dict[str, Any]:
            """Start tracking a medicine prescribed in Luna Lexia, by its source_key from list_medicines.

            The Health tab's medicine calendar then shows it, and each dose of the day can be logged as taken or missed.
            Its doses follow the printed schedule; change them with set_medicine_doses.
            Tracking one that was tracked before tracks it again, with its log.
            """
            prescribed = next((item for item in medicines.overview(LocalClock.today())["prescribed"]
                               if item["source_key"] == source_key), None)
            if prescribed is None:
                raise ValueError(f"No prescribed medicine has source_key {source_key!r}; call list_medicines.")
            fields = {key: prescribed[key] for key in MedicineCreate.model_fields if key in prescribed}
            return medicines.track(MedicineCreate.model_validate(fields))

        @server.tool()
        def set_medicine_doses(medicine: str, dose_times: dict[Slot, str]) -> dict[str, Any]:
            """Set how many times a day a tracked medicine is taken, and when.

            medicine is its id or name from list_medicines. dose_times replaces its doses: each part of the day it
            is taken (morning, noon, evening, night) with a time (HH:MM, 24-hour), e.g. three times a day:
            {"morning": "08:00", "noon": "14:00", "night": "22:00"}. Doses already logged are kept.
            """
            return medicines.update(medicines.find(medicine)["id"], MedicineUpdate(dose_times=dose_times))

        @server.tool()
        def get_medicines_due(day: str | None = None) -> dict[str, Any]:
            """The tracked medicines to take on a YYYY-MM-DD day (default today, Asia/Kolkata), and whether they were.

            Each has id, name, strength, form, timing, and doses, one per dose of the day: slot (morning, noon,
            evening, night), at (HH:MM, when it is due), and taken: true (taken), false (missed), or null (not logged
            yet). remind_at and taken beside them sum up the day: the first dose not logged yet, and null until all
            are logged. A medicine is due between its start_date and end_date.
            time is the time now (HH:MM, Asia/Kolkata): a dose whose at has passed and is not logged is late.
            """
            now = LocalClock.now()
            return {**medicines.due(self.optional_date(day) or now.date()), "time": now.strftime("%H:%M")}

        @server.tool()
        def log_medicine_dose(
            medicine: str, taken: bool = True, day: str | None = None, slot: Slot | Literal["all"] | None = None
        ) -> dict[str, Any]:
            """Log a tracked medicine's dose on a YYYY-MM-DD day (default today, Asia/Kolkata) as taken or missed.

            medicine is its id or name from list_medicines (part of the name is enough, e.g. "atorvastatin").
            taken is false when the dose was missed. slot is which dose of the day: morning, noon, evening, night,
            or "all". Leave it out for a medicine taken once a day, or for today's dose due about now; the reply's
            logged says which it was, so tell the user. Logging a dose again replaces it.
            """
            row = medicines.find(medicine)
            on = self.optional_date(day) or LocalClock.today()
            return {"medicine": row["name"], "day": on.isoformat(), "logged": medicines.log(row["id"], on, taken, slot)}
