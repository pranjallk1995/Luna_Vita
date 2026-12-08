"""Compose and run the Luna Vita MCP and HTTP server."""

from app.transport.branding import ServerBranding
from app.core import tenancy
from app.core.config import AppConfig
from app.data.database import Database
from app.transport.luna_mcp import LunaMCP
from app.transport.http_routes import LunaVitaHTTPRoutes
from app.transport.mcp_tools import SERVER_INSTRUCTIONS, LunaVitaMCPTools
from app.data.repositories import (
    AnalysisRangeRepository,
    DailyLogRepository,
    ExerciseRepository,
    FoodAliasRepository,
    FoodImageRepository,
    FoodRepository,
    MeasurementRepository,
    MedicineRepository,
    RecommendationRepository,
    VerdictRepository,
    WaterRepository,
    WorkoutRepository,
)
from app.services.application import (
    AnalysisService,
    BodyCompositionService,
    DayContextService,
    FoodService,
    LunaVitaService,
    MeasurementService,
    ProfileService,
    ReportService,
    WaterService,
    WorkoutService,
)
from app.services.averages import RunningAverages
from app.integrations.lexia import LexiaHealthReports
from app.integrations.local_images import LocalDrawings, LocalImageModel
from app.integrations.visia import VisiaImageCatalog
from app.services.health_reports import HealthReportService
from app.services.medicines import MedicineService


class LunaVitaApplication:
    """Compose and own the concrete Luna Vita dependencies."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.database = Database(config.database_url)
        self.database.open()
        self.database.initialize_schema()
        self.service = self._build_service()
        self.branding = ServerBranding(config.mcp_public_url)
        self.mcp = LunaMCP(
            "LunaVita",
            app="vita",
            remove_user=self.remove_user,
            public_url=config.mcp_public_url or f"http://localhost:{config.port}",
            api_token=config.api_token,
            icons=self.branding.mcp_icons(),
            instructions=SERVER_INSTRUCTIONS,
            host=config.host,
            port=config.port,
            stateless_http=True,
            json_response=True,
        )
        LunaVitaMCPTools(self.mcp, self.service)
        LunaVitaHTTPRoutes(self.mcp, self.service, self.branding)
        with tenancy.acting_as(tenancy.OWNER):
            self.service.food.placeholder()  # warns at startup when it is missing

    def _build_service(self) -> LunaVitaService:
        food_entries = FoodRepository(self.database)
        aliases = FoodAliasRepository(self.database)
        food_images = FoodImageRepository(self.database)
        food = FoodService(food_entries, VisiaImageCatalog(
            self.config.visia_api_url,
            self.config.placeholder_image_id,
            companion_token=self.config.visia_companion_token,
        ), aliases, food_images, LocalDrawings(LocalImageModel(self.config.imagegen_url)))
        measurement_entries = MeasurementRepository(self.database)
        recommendations = RecommendationRepository(self.database)
        measurements = MeasurementService(measurement_entries)
        days = DayContextService(DailyLogRepository(self.database))
        lexia = LexiaHealthReports(self.config.lexia_api_url, self.config.lexia_api_token)
        return LunaVitaService(
            food=food,
            measurements=measurements,
            body=BodyCompositionService(measurement_entries, recommendations),
            days=days,
            profile=ProfileService(recommendations),
            reports=ReportService(food, measurements, days),
            analysis=AnalysisService(
                food_entries,
                VerdictRepository(self.database),
                AnalysisRangeRepository(self.database),
                aliases,
                food_images,
            ),
            workouts=WorkoutService(
                WorkoutRepository(self.database), ExerciseRepository(self.database)
            ),
            averages=RunningAverages(food_entries, measurement_entries, recommendations),
            water=WaterService(WaterRepository(self.database)),
            health_reports=HealthReportService(lexia),
            medicines=MedicineService(MedicineRepository(self.database), lexia),
        )

    def remove_user(self, user_id: str) -> None:
        """Delete everything this person has in this app."""
        self.database.tenants.remove(user_id)


    def run(self) -> None:
        try:
            self.mcp.run(transport="streamable-http")
        finally:
            self.database.close()


application = LunaVitaApplication(AppConfig.from_env())
mcp = application.mcp
app = mcp.streamable_http_app()

if __name__ == "__main__":
    application.run()
