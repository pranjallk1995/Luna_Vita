"""REST routes used by the Luna Vita Streamlit dashboard."""

import inspect

import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import anyio
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from app.transport.branding import ServerBranding
from app.core.errors import NotFoundError
from app.core.models import (
    AnalysisRange,
    DailyLogUpsert,
    ExerciseBatch,
    ExerciseEntry,
    FoodEntryCreate,
    HealthMeasurementBatchCreate,
    HealthMeasurementCreate,
    MedicineCreate,
    MedicineDose,
    MedicineUpdate,
    WaterEntryCreate,
    WaterGoalUpdate,
    WorkoutBatch,
    WorkoutRecord,
)
from app.core.clock import LocalClock
from app.integrations.lexia import LexiaUnavailableError
from app.services.analysis import FoodWeight
from app.services.application import LunaVitaService


async def answer(handler, request):
    """A route's answer: a plain handler runs on the event loop as it is, a coroutine handler is awaited."""
    result = handler(request)
    return await result if inspect.isawaitable(result) else result


# A route handler: a plain function, or a coroutine function when it awaits something.
Handler = Callable[[Request], Any]
NO_CONTENT = 204


class LunaVitaHTTPRoutes:
    """Translate HTTP requests into service calls and results into JSON."""

    def __init__(
        self, server: FastMCP, service: LunaVitaService, branding: ServerBranding
    ) -> None:
        self.server = server
        self.service = service
        self.branding = branding
        self._register()

    @classmethod
    def json_value(cls, value: Any) -> Any:
        """Convert service values into JSON-compatible primitives."""
        if isinstance(value, BaseModel):
            return cls.json_value(value.model_dump())
        if isinstance(value, BaseException):
            return str(value)
        if isinstance(value, dict):
            return {key: cls.json_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls.json_value(item) for item in value]
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return float(value)
        return value

    @classmethod
    def response(cls, value: Any, status: int = 200) -> Response:
        if isinstance(value, Response):
            return value
        if status == NO_CONTENT:
            return Response(status_code=NO_CONTENT)
        return JSONResponse(cls.json_value(value), status_code=status)

    @classmethod
    def error(cls, error: Exception) -> Response:
        if isinstance(error, ValidationError):
            return cls.response({"error": "Invalid request", "details": error.errors()}, 422)
        if isinstance(error, (NotFoundError, FileNotFoundError)):
            return cls.response({"error": str(error) or "Not found"}, 404)
        if isinstance(error, (ValueError, TypeError)):
            return cls.response({"error": str(error)}, 400)
        return cls.response({"error": str(error)}, 500)

    @staticmethod
    async def payload(request: Request, model: type[BaseModel]) -> Any:
        return model.model_validate(await request.json())

    @staticmethod
    def path_id(request: Request) -> int:
        return int(request.path_params["entry_id"])

    @staticmethod
    def path_day(request: Request) -> date:
        return date.fromisoformat(request.path_params["day"])

    @staticmethod
    def query_date(request: Request, name: str) -> date | None:
        value = request.query_params.get(name)
        return date.fromisoformat(value) if value else None

    @staticmethod
    def bounded_limit(request: Request) -> int:
        limit = int(request.query_params.get("limit", "100"))
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        return limit

    @staticmethod
    def found(value: Any, message: str) -> Any:
        """Return ``value``, raising a 404 when the target row did not exist."""
        if value is None or value is False:
            raise NotFoundError(message)
        return value

    def route(self, method: str, path: str, handler: Handler, status: int = 200) -> None:
        """Register ``handler`` with uniform error translation."""

        async def endpoint(request: Request) -> Response:
            try:
                return self.response(await answer(handler, request), status)
            except Exception as error:
                return self.error(error)

        self.server.custom_route(path, methods=[method])(endpoint)

    ICON_HEADERS = {
        "Cache-Control": "public, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    }

    def _register_icons(self) -> None:
        """Favicon and PNG icons for MCP connector clients that fetch them by URL."""
        branding = self.branding

        def favicon(request: Request):
            return FileResponse(
                branding.favicon_path(), media_type="image/x-icon", headers=self.ICON_HEADERS
            )

        def icon(request: Request):
            return FileResponse(
                branding.icon_path(request.path_params["name"]),
                media_type="image/png",
                headers=self.ICON_HEADERS,
            )

        def home(request: Request):
            return HTMLResponse(branding.home_page(), headers=self.ICON_HEADERS)

        self.route("GET", "/", home)
        self.route("GET", "/favicon.ico", favicon)
        self.route("GET", "/icons/{name}", icon)

    def _register(self) -> None:
        self.route("GET", "/health", self.health)
        self._register_icons()
        self._register_food()
        self._register_measurements()
        self._register_days()
        self._register_workouts()
        self._register_water()
        self._register_health_reports()
        self._register_medicines()

    def health(self, request: Request) -> dict:
        return {"status": "ok", "service": "luna-vita"}

    def _register_food(self) -> None:
        food = self.service.food
        missing = "Food entry not found"

        async def create(request: Request):
            return food.record(await self.payload(request, FoodEntryCreate))

        def read(request: Request):
            rows = food.list(
                self.query_date(request, "start"),
                self.query_date(request, "end"),
                self.bounded_limit(request),
            )
            # Each entry's weight in grams, read from its quantity, for sorting by protein per 100 g.
            return [{**row, "grams": FoodWeight.grams(row.get("quantity"))} for row in rows]

        async def replace(request: Request):
            entry = await self.payload(request, FoodEntryCreate)
            return self.found(food.update(self.path_id(request), entry), missing)

        def delete(request: Request):
            self.found(food.remove(self.path_id(request)), missing)

        async def store_image(request: Request):
            payload = await request.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("food_name"), str):
                raise ValueError("Send the food_name and the image as content_base64.")
            source = {"content_base64": payload.get("content_base64")}
            return await anyio.to_thread.run_sync(food.update_image, payload["food_name"], source)

        async def drawing_availability(request: Request):
            return await anyio.to_thread.run_sync(food.drawing_availability)

        async def draw_image(request: Request):
            payload = await request.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("food_name"), str):
                raise ValueError("Send the food_name, and optionally details describing the dish.")
            details = payload.get("details") or ""
            if not isinstance(details, str):
                raise ValueError("details must be text.")
            return await anyio.to_thread.run_sync(food.draw_image, payload["food_name"], details)

        def drawing(request: Request):
            return food.drawing(request.path_params["drawing_id"])

        async def placeholder(request: Request):
            return {"image_url": await anyio.to_thread.run_sync(food.placeholder)}

        # The UI's "Add image": stored in Luna Visia, then shown on every entry of the food.
        self.route("POST", "/api/food-images", store_image, 201)
        self.route("GET", "/api/food-images/placeholder", placeholder)
        # The UI's "Draw it": Luna Sentia's image model draws the food in the background, then it is stored as above.
        self.route("GET", "/api/food-images/drawings", drawing_availability)
        self.route("POST", "/api/food-images/drawings", draw_image, 202)
        self.route("GET", "/api/food-images/drawings/{drawing_id}", drawing)
        self.route("POST", "/api/food", create, 201)
        self.route("GET", "/api/food", read)
        self.route("PUT", "/api/food/{entry_id}", replace)
        self.route("DELETE", "/api/food/{entry_id}", delete, NO_CONTENT)

    def _register_measurements(self) -> None:
        measurements = self.service.measurements
        missing = "Measurement not found"

        async def create(request: Request):
            return measurements.record(await self.payload(request, HealthMeasurementCreate))

        async def create_batch(request: Request):
            batch = await self.payload(request, HealthMeasurementBatchCreate)
            return measurements.record_many(batch.measurements)

        def read(request: Request):
            return measurements.list(
                request.query_params.get("metric"), self.bounded_limit(request)
            )

        def body_composition(request: Request):
            return self.service.body.series(
                date.fromisoformat(request.query_params.get("start", "")),
                date.fromisoformat(request.query_params.get("end", "")),
            )

        async def replace(request: Request):
            entry = await self.payload(request, HealthMeasurementCreate)
            return self.found(measurements.update(self.path_id(request), entry), missing)

        def delete(request: Request):
            self.found(measurements.remove(self.path_id(request)), missing)

        self.route("POST", "/api/measurements", create, 201)
        self.route("POST", "/api/measurements/batch", create_batch, 201)
        self.route("GET", "/api/measurements", read)
        self.route("GET", "/api/body-composition", body_composition)
        self.route("PUT", "/api/measurements/{entry_id}", replace)
        self.route("DELETE", "/api/measurements/{entry_id}", delete, NO_CONTENT)

    def _register_days(self) -> None:
        service = self.service

        def food_analysis(request: Request):
            return service.analysis.analyze(
                self.query_date(request, "start"), self.query_date(request, "end")
            )

        def displayed_analysis(request: Request):
            return service.analysis.analyze_displayed(self.query_date(request, "day"))

        async def set_range(request: Request):
            return service.analysis.set_range(await self.payload(request, AnalysisRange))

        def reset_range(request: Request):
            return service.analysis.reset_range()

        def recommendations(request: Request):
            return service.profile.get()

        def summary(request: Request):
            return service.food.totals(self.path_day(request))

        def read_day(request: Request):
            return service.days.get(self.path_day(request))

        async def save_day(request: Request):
            entry = await self.payload(request, DailyLogUpsert)
            return service.days.save(self.path_day(request), entry)

        def daily_report(request: Request):
            day = self.path_day(request)
            filename = service.reports.filename(day)
            return Response(
                service.reports.daily_pdf(day),
                media_type="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        self.route("GET", "/api/analysis", food_analysis)
        self.route("GET", "/api/analysis/displayed", displayed_analysis)
        self.route("PUT", "/api/analysis/range", set_range)
        self.route("DELETE", "/api/analysis/range", reset_range)
        self.route("GET", "/api/recommendations", recommendations)
        self.route("GET", "/api/summary/{day}", summary)
        self.route("GET", "/api/days/{day}", read_day)
        self.route("PUT", "/api/days/{day}", save_day)
        self.route("GET", "/api/reports/daily/{day}", daily_report)

    def _register_water(self) -> None:
        water = self.service.water

        def read_day(request: Request):
            return water.day(self.path_day(request))

        def history(request: Request):
            return water.history(self.query_date(request, "start"), self.query_date(request, "end"))

        async def create(request: Request):
            return water.record(await self.payload(request, WaterEntryCreate))

        def delete(request: Request):
            self.found(water.remove(self.path_id(request)), "Water entry not found")

        async def set_goal(request: Request):
            return water.set_goal((await self.payload(request, WaterGoalUpdate)).goal_ml)

        self.route("GET", "/api/water", history)
        self.route("POST", "/api/water", create, 201)
        self.route("PUT", "/api/water/goal", set_goal)
        self.route("GET", "/api/water/{day}", read_day)
        self.route("DELETE", "/api/water/{entry_id}", delete, NO_CONTENT)

    def _register_health_reports(self) -> None:
        """Lab reports stored in Luna Lexia, read live; 503 when Lexia is off or unreachable."""
        reports = self.service.health_reports
        if reports is None:
            return

        def unavailable(error: LexiaUnavailableError) -> Response:
            return self.response({"error": str(error), "lexia_unavailable": True}, 503)

        async def listing(request: Request):
            only = request.query_params.get("out_of_range", "").lower() in {"1", "true", "yes"}
            try:
                return await anyio.to_thread.run_sync(reports.reports, request.query_params.get("test") or None, only)
            except LexiaUnavailableError as error:
                return unavailable(error)

        async def trend(request: Request):
            try:
                return await anyio.to_thread.run_sync(reports.trend, request.query_params.get("test", ""))
            except LexiaUnavailableError as error:
                return unavailable(error)

        async def file(request: Request):
            try:
                data, media_type, name = await anyio.to_thread.run_sync(reports.file, request.path_params["document_id"])
            except LexiaUnavailableError as error:
                return unavailable(error)
            safe = re.sub(r'[^\w. -]+', "_", name)[:120] or "health-report.pdf"
            return Response(data, media_type=media_type, headers={
                "Content-Disposition": f'inline; filename="{safe}"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            })

        self.route("GET", "/api/health-reports", listing)
        self.route("GET", "/api/health-reports/trend", trend)
        self.route("GET", "/api/health-reports/{document_id}/file", file)

    def _register_medicines(self) -> None:
        """Medicines picked from prescriptions in Luna Lexia, and each dose of the day: taken or missed."""
        medicines = self.service.medicines
        if medicines is None:
            return

        async def overview(request: Request):
            # Reads the prescriptions from Lexia: off the event loop.
            return await anyio.to_thread.run_sync(medicines.overview, LocalClock.today())

        async def track(request: Request):
            return medicines.track(await self.payload(request, MedicineCreate))

        async def update(request: Request):
            return medicines.update(self.path_id(request), await self.payload(request, MedicineUpdate))

        def doses(request: Request):
            return medicines.doses(
                date.fromisoformat(request.query_params.get("start", "")),
                date.fromisoformat(request.query_params.get("end", "")),
            )

        def due(request: Request):
            return medicines.due(self.query_date(request, "day") or LocalClock.today())

        async def log(request: Request):
            dose = await self.payload(request, MedicineDose)
            return medicines.log(self.path_id(request), self.path_day(request), dose.taken, dose.slot)

        def clear(request: Request):
            slot = request.query_params.get("slot")
            self.found(medicines.clear(self.path_id(request), self.path_day(request), slot), "That dose was not logged")

        self.route("GET", "/api/medicines", overview)
        self.route("POST", "/api/medicines", track, 201)
        self.route("GET", "/api/medicines/doses", doses)
        self.route("GET", "/api/medicines/due", due)
        self.route("PUT", "/api/medicines/{entry_id}", update)
        self.route("PUT", "/api/medicines/{entry_id}/doses/{day}", log)
        self.route("DELETE", "/api/medicines/{entry_id}/doses/{day}", clear, NO_CONTENT)

    def _register_workouts(self) -> None:
        workouts = self.service.workouts

        def read(request: Request):
            return workouts.list(
                date.fromisoformat(request.query_params.get("start", "")),
                date.fromisoformat(request.query_params.get("end", "")),
            )

        async def record(request: Request):
            entry = await self.payload(request, WorkoutRecord)
            return workouts.record(self.path_day(request), entry)

        def delete(request: Request):
            self.found(workouts.remove(self.path_day(request)), "Workout record not found")

        async def record_batch(request: Request):
            return workouts.record_many(await self.payload(request, WorkoutBatch))

        def summary(request: Request):
            return workouts.summary(
                date.fromisoformat(request.query_params.get("start", "")),
                date.fromisoformat(request.query_params.get("end", "")),
            )

        def read_exercises(request: Request):
            return workouts.list_exercises(
                date.fromisoformat(request.query_params.get("start", "")),
                date.fromisoformat(request.query_params.get("end", "")),
            )

        async def add_exercises(request: Request):
            return workouts.add_exercises(await self.payload(request, ExerciseBatch))

        async def replace_exercise(request: Request):
            entry = await self.payload(request, ExerciseEntry)
            return self.found(
                workouts.update_exercise(self.path_id(request), entry), "Exercise not found"
            )

        def delete_exercise(request: Request):
            self.found(workouts.remove_exercise(self.path_id(request)), "Exercise not found")

        self.route("GET", "/api/workouts/exercises", read_exercises)
        self.route("POST", "/api/workouts/exercises", add_exercises, 201)
        self.route("PUT", "/api/workouts/exercises/{entry_id}", replace_exercise)
        self.route("DELETE", "/api/workouts/exercises/{entry_id}", delete_exercise, NO_CONTENT)
        self.route("GET", "/api/workouts", read)
        self.route("GET", "/api/workouts/summary", summary)
        self.route("POST", "/api/workouts/batch", record_batch, 201)
        self.route("PUT", "/api/workouts/{day}", record)
        self.route("DELETE", "/api/workouts/{day}", delete, NO_CONTENT)
