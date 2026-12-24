"""Configuration: settings from the environment, and iRail's fixed details."""

import os
import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    ValidationError,
    field_validator,
)

from trains_mcp import __version__
from trains_mcp.errors import ConfigError

IRAIL_BASE_URL = "https://api.irail.be/v1"
IRAIL_MAX_RATE = 3
"""Requests per second that iRail allows per IP address, on top of a burst of 5."""

USER_AGENT = f"trains-mcp/{__version__}"
HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

BRUSSELS = ZoneInfo("Europe/Brussels")

STATION_ID = re.compile(r"BE\.NMBS\.\d{9}")

# The end of a train's name: "2607" in "IC 2607", or "IC2607" when written together. iRail
# finds a train by the number alone, but only iRail can tell where it starts in "S53687".
# "S1" on its own is a line, not a train.
TRAIN_NUMBER = re.compile(r"(?:^|[\s.-])(?!S\d{1,2}$)(\d{1,6}|[A-Z]+\d{1,7})$")

# iRail answers with a server error for dates outside the timetable it has. It doesn't
# say how far that goes, so past this distance the error mentions the date as a possible cause.
FAR_DATE = timedelta(days=60)


class Settings(BaseModel):
    """What a deployment can change, read from environment variables."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    rate_per_sec: Annotated[float, Field(gt=0, le=IRAIL_MAX_RATE)] = Field(
        default=2.0, alias="IRAIL_RATE_PER_SEC"
    )
    live_ttl: NonNegativeFloat = Field(default=30.0, alias="TRAINS_MCP_LIVE_TTL")
    disruptions_ttl: NonNegativeFloat = Field(default=300.0, alias="TRAINS_MCP_DISRUPTIONS_TTL")
    stations_ttl: NonNegativeFloat = Field(default=86400.0, alias="TRAINS_MCP_STATIONS_TTL")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO", alias="LOG_LEVEL"
    )

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        env_names = {f.alias for f in cls.model_fields.values() if f.alias is not None}
        try:
            return cls.model_validate({k: v for k, v in env.items() if k in env_names})
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in exc.errors()
            )
            raise ConfigError(f"Invalid configuration: {problems}") from exc
