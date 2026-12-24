"""The MCP server: tools and wiring."""

import logging
import sys
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from trains_mcp import __version__
from trains_mcp.config import IRAIL_BASE_URL, Settings
from trains_mcp.errors import ConfigError, InvalidInputError, NotFoundError, TrainsError
from trains_mcp.irail import IRail, about_station
from trains_mcp.log import configure_logging
from trains_mcp.models import (
    Board,
    Direction,
    DisruptionKind,
    Disruptions,
    Language,
    StationMatch,
    StationMatches,
    TrainRun,
    TripPlan,
)
from trains_mcp.stations import EXACT
from trains_mcp.times import Day, When, to_brussels
from trains_mcp.upstream.client import UpstreamClient
from trains_mcp.upstream.ratelimit import RateLimiter

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
Belgian trains (SNCB/NMBS), live, from iRail: stations, departures and arrivals, trips between two
stations, one train with all its stops, and disruptions. Station arguments take a name in Dutch,
French or English, or an id, so there is no need to call find_station first. Pass a name on as the
user gave it, such as "Gent", unless the conversation makes clear which station they mean: if it
fits several, the error lists them, so the user can choose. To follow a train, use its name as
next_trains and plan_trip return it, such as "IC 2607". Times are Belgian local time. It covers
trains from station to station only: no addresses, no trams or metro, no fares.
"""

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)


@dataclass(frozen=True, slots=True)
class AppContext:
    irail: IRail


def build_irail(settings: Settings) -> IRail:
    client = UpstreamClient(
        "iRail", base_url=IRAIL_BASE_URL, limiter=RateLimiter(settings.rate_per_sec)
    )
    return IRail(
        client,
        live_ttl=settings.live_ttl,
        disruptions_ttl=settings.disruptions_ttl,
        stations_ttl=settings.stations_ttl,
    )


@contextmanager
def reporting_errors() -> Generator[None]:
    """Turn expected failures into MCP tool errors the model can read and act on."""
    try:
        yield
    except TrainsError as exc:
        logger.info("tool error", extra={"error": type(exc).__name__})
        raise ToolError(str(exc)) from exc


def _irail(ctx: Context[AppContext]) -> IRail:
    return ctx.request_context.lifespan_context.irail


type StationArgument = Annotated[
    str,
    Field(
        min_length=1,
        description="Station name in Dutch, French or English, or a station id.",
    ),
]
type LanguageArgument = Annotated[
    Language, Field(description="Language of station names and messages in the result.")
]


async def find_station(
    query: Annotated[
        str,
        Field(min_length=1, description="All or part of a name. Accents and typos don't matter."),
    ],
    ctx: Context[AppContext],
    limit: Annotated[int, Field(ge=1, le=50, description="Number of stations.")] = 5,
) -> StationMatches:
    """Find railway stations by name, with their id, names in three languages and coordinates.

    Use it to look up a station, or to list the stations of a city. The other tools accept names
    themselves.
    """
    with reporting_errors():
        matches = (await _irail(ctx).stations()).search(query)
        if not matches:
            raise NotFoundError(f"No station matches {query!r}. Try another spelling.")
    return StationMatches(
        query=query,
        total=len(matches),
        stations=[StationMatch(**dict(m.station), exact=m.score == EXACT) for m in matches[:limit]],
    )


async def next_trains(
    station: StationArgument,
    ctx: Context[AppContext],
    direction: Annotated[
        Direction, Field(description="Trains leaving from the station, or arriving at it.")
    ] = "departures",
    at: Annotated[
        When | None,
        Field(description="From this Belgian local time on, e.g. 2026-12-28T09:00. Default: now."),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Number of trains.")] = 10,
    language: LanguageArgument = "en",
) -> Board:
    """Get the next departures or arrivals at a station: delays, cancellations and platforms.

    Without a time it covers the next hour, and trains that are running late. To find trains to a
    given destination, use plan_trip.
    """
    with reporting_errors():
        when = None if at is None else to_brussels(at)
        irail = _irail(ctx)
        resolved = (await irail.stations()).resolve(station)
        return await irail.board(resolved, direction, when, limit, language)


async def plan_trip(
    origin: StationArgument,
    destination: StationArgument,
    ctx: Context[AppContext],
    depart_at: Annotated[
        When | None,
        Field(
            description=(
                "Leave at or after this Belgian local time, e.g. 2026-12-28T09:00. Default: now."
            )
        ),
    ] = None,
    arrive_by: Annotated[
        When | None,
        Field(description="Arrive at or before this Belgian local time, instead of depart_at."),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=10, description="Number of trips.")] = 5,
    language: LanguageArgument = "en",
) -> TripPlan:
    """Plan a train trip between two stations, with changes, duration, delays and cancellations.

    With arrive_by, the last trip in the result is the latest one that arrives in time.
    """
    with reporting_errors():
        if depart_at is not None and arrive_by is not None:
            raise InvalidInputError("Give depart_at or arrive_by, not both.")
        given = depart_at if arrive_by is None else arrive_by
        when = None if given is None else to_brussels(given)
        irail = _irail(ctx)
        stations = await irail.stations()
        return await irail.trips(
            stations.resolve(origin),
            stations.resolve(destination),
            "departure" if arrive_by is None else "arrival",
            when,
            limit,
            language,
        )


async def follow_train(
    train: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Type and number as the other tools return them, e.g. IC 2607 or S10 2067. The "
                "number alone also works."
            ),
        ),
    ],
    ctx: Context[AppContext],
    date: Annotated[
        Day | None,
        Field(description="A later day, e.g. 2026-12-28, for the timetable only. Default: today."),
    ] = None,
    language: LanguageArgument = "en",
) -> TrainRun:
    """Follow one train: all its stops with times, delays, platforms and cancellations.

    It says which stop the train reached last and which one is next, not where it is in between.
    iRail finds a train by its number and ignores the type, so check the train in the result.
    """
    with reporting_errors():
        return await _irail(ctx).train(train, date, language)


async def disruptions(
    ctx: Context[AppContext],
    kind: Annotated[
        Literal["all"] | DisruptionKind,
        Field(description="disturbance for current problems, planned for engineering works."),
    ] = "all",
    station: Annotated[
        str | None,
        Field(
            min_length=1,
            description=(
                "Only messages that mention this station or place. SNCB/NMBS often abbreviates "
                "names, so leave this out if nothing comes back."
            ),
        ),
    ] = None,
    language: LanguageArgument = "en",
) -> Disruptions:
    """Get the current disturbances and planned works on the Belgian railways."""
    with reporting_errors():
        irail = _irail(ctx)
        current = await irail.disruptions(language)
        items = [d for d in current.items if kind in ("all", d.kind)]
        if station is not None:
            index = await irail.stations()
            try:
                names = index.names(index.resolve(station))
            except (InvalidInputError, NotFoundError):
                # A city with several stations, or a place without one, still works as text.
                names = frozenset()
            items = about_station(items, station, names)
    return current.model_copy(update={"items": items})


def create_server(settings: Settings) -> MCPServer[AppContext]:
    """Build the server. Its HTTP client is closed when it shuts down, so run it once."""
    irail = build_irail(settings)

    @asynccontextmanager
    async def lifespan(_server: MCPServer[AppContext]) -> AsyncGenerator[AppContext]:
        try:
            yield AppContext(irail=irail)
        finally:
            await irail.aclose()

    server = MCPServer(
        "trains-mcp",
        version=__version__,
        instructions=INSTRUCTIONS,
        lifespan=lifespan,
        log_level=settings.log_level,
    )
    for tool in (find_station, next_trains, plan_trip, follow_train, disruptions):
        server.tool(annotations=READ_ONLY)(tool)
    return server


def main() -> None:
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        configure_logging("INFO")
        logger.error("cannot start: %s", exc)  # noqa: TRY400 - the message is the whole story
        sys.exit(2)

    configure_logging(settings.log_level)
    logger.info("starting trains-mcp", extra={"version": __version__})
    create_server(settings).run()
