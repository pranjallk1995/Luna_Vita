"""Validated runtime configuration for the Luna Vita backend."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlparse
from zoneinfo import ZoneInfo


def refuse(problem: bool, message: str) -> None:
    """Stop at start-up with ``message`` when a setting has ``problem``."""
    if problem:
        raise RuntimeError(message)


@dataclass(frozen=True)
class AppConfig:
    """Immutable backend settings loaded from environment variables."""

    # Hosts where MCP_PUBLIC_URL may be plain HTTP: a local start without a tunnel.
    LOCAL_HOSTS: ClassVar[frozenset[str]] = frozenset({"localhost", "127.0.0.1"})
    ASSET_DIR: ClassVar[Path] = Path(__file__).resolve().parent.parent / "assets"
    # Calendar days, "today", and logged times all resolve in this timezone.
    TIMEZONE: ClassVar[ZoneInfo] = ZoneInfo("Asia/Kolkata")
    MAX_PAGE_SIZE: ClassVar[int] = 500
    MAX_WINDOW_DAYS: ClassVar[int] = 366
    MAX_SERIES_DAYS: ClassVar[int] = 366
    # Storing a new food image waits for Visia to caption it with its vision model.
    VISIA_STORE_TIMEOUT_SECONDS: ClassVar[float] = 300.0
    VISIA_STORE_ATTEMPTS: ClassVar[int] = 3

    database_url: str
    api_token: str
    visia_api_url: str = "http://luna-visia-mcp:8000"
    # The food placeholder image stored in Luna Visia, shown when no Visia image fits a food.
    # Set LUNAVITA_PLACEHOLDER_IMAGE_ID to its ID once it is stored.
    placeholder_image_id: str = "858eafb0-73ad-4717-8095-8cef43c62d3c"
    # Credential for storing new food images in Luna Visia ("" = linking existing ones only).
    visia_companion_token: str = ""
    # Luna Lexia, where lab report PDFs are stored and read ("" token = health reports off).
    lexia_api_url: str = "http://luna-lexia-mcp:8000"
    lexia_api_token: str = ""
    host: str = "0.0.0.0"
    port: int = 8000
    # Public HTTPS origin of this MCP server, used for icon URLs ("" = embedded icons only).
    mcp_public_url: str = ""
    # Luna Sentia's image model, which draws food pictures on this machine ("" = off).
    imagegen_url: str = "http://luna-sentia-imagegen:8000"

    @classmethod
    def from_env(cls) -> "AppConfig":
        """Build and validate backend configuration from the environment."""
        database_url = os.getenv("DATABASE_URL", "").strip()
        refuse(not database_url, "DATABASE_URL is required.")
        api_token = os.getenv("LUNAVITA_API_TOKEN", "").strip()
        refuse(len(api_token) < 32, "LUNAVITA_API_TOKEN must contain at least 32 characters.")
        visia_api_url = os.getenv("LUNAVISIA_API_URL", cls.visia_api_url).strip().rstrip("/")
        parsed = urlparse(visia_api_url)
        refuse(
            parsed.scheme not in {"http", "https"} or not parsed.netloc,
            "LUNAVISIA_API_URL must be a valid HTTP(S) URL.",
        )
        placeholder_image_id = os.getenv(
            "LUNAVITA_PLACEHOLDER_IMAGE_ID", cls.placeholder_image_id
        ).strip()
        refuse(not placeholder_image_id, "LUNAVITA_PLACEHOLDER_IMAGE_ID cannot be blank.")
        visia_companion_token = os.getenv("LUNAVISIA_COMPANION_TOKEN", "").strip()
        refuse(
            visia_companion_token and len(visia_companion_token) < 32,
            "LUNAVISIA_COMPANION_TOKEN must contain at least 32 characters.",
        )
        lexia_api_url = os.getenv("LUNALEXIA_API_URL", cls.lexia_api_url).strip().rstrip("/")
        parsed_lexia = urlparse(lexia_api_url)
        refuse(
            parsed_lexia.scheme not in {"http", "https"} or not parsed_lexia.netloc,
            "LUNALEXIA_API_URL must be a valid HTTP(S) URL.",
        )
        lexia_api_token = os.getenv("LUNALEXIA_API_TOKEN", "").strip()
        refuse(
            lexia_api_token and len(lexia_api_token) < 32,
            "LUNALEXIA_API_TOKEN must contain at least 32 characters.",
        )
        mcp_public_url = os.getenv("MCP_PUBLIC_URL", "").strip().rstrip("/")
        if mcp_public_url:
            parsed_public_url = urlparse(mcp_public_url)
            local = parsed_public_url.scheme == "http" and parsed_public_url.hostname in cls.LOCAL_HOSTS
            refuse(
                not (parsed_public_url.scheme == "https" or local) or not parsed_public_url.netloc,
                "MCP_PUBLIC_URL must be an HTTPS URL, or HTTP on localhost.",
            )
        imagegen_url = os.getenv("SENTIA_IMAGEGEN_URL", cls.imagegen_url).strip().rstrip("/")
        if imagegen_url:
            parsed_imagegen = urlparse(imagegen_url)
            refuse(
                parsed_imagegen.scheme not in {"http", "https"} or not parsed_imagegen.netloc,
                "SENTIA_IMAGEGEN_URL must be a valid HTTP(S) URL, or empty to turn local pictures off.",
            )
        return cls(
            imagegen_url=imagegen_url,
            mcp_public_url=mcp_public_url,
            database_url=database_url,
            api_token=api_token,
            visia_api_url=visia_api_url,
            placeholder_image_id=placeholder_image_id,
            visia_companion_token=visia_companion_token,
            lexia_api_url=lexia_api_url,
            lexia_api_token=lexia_api_token,
        )
