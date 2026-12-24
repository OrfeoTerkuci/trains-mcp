"""The ``check`` command.

It prints to the terminal, so nothing the server runs may import this module: under the
server, stdout carries the MCP protocol.
"""

import asyncio
import sys
from collections.abc import Awaitable

from trains_mcp import server
from trains_mcp.config import Settings
from trains_mcp.errors import ConfigError, NotFoundError, TrainsError
from trains_mcp.irail import IRail
from trains_mcp.log import configure_logging

CHECK_ORIGIN = "BE.NMBS.008892007"  # Gent-Sint-Pieters
CHECK_DESTINATION = "BE.NMBS.008813003"  # Brussel-Centraal


def run() -> int:
    """Run the check and return its exit code."""
    # The command reports failures itself, so the request logs would only repeat them.
    configure_logging("ERROR")
    try:
        return asyncio.run(check(Settings.from_env()))
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 1


async def check(settings: Settings) -> int:
    """Ask iRail for each kind of data. Returns 1 if any of them fails."""
    irail = server.build_irail(settings)
    try:
        results = await asyncio.gather(
            _report("stations", _stations(irail)),
            _report("departures", _departures(irail)),
            _report("trips", _trips(irail)),
            _report("train", _train(irail)),
            _report("disruptions", _disruptions(irail)),
        )
    finally:
        await irail.aclose()
    return 0 if all(results) else 1


async def _report(what: str, answer: Awaitable[str]) -> bool:
    try:
        detail = await answer
    except TrainsError as exc:
        print(f"[fail] {what}: {exc}")
        return False
    print(f"[ ok ] {what}: {detail}")
    return True


async def _stations(irail: IRail) -> str:
    return f"{len(await irail.stations())} stations"


async def _departures(irail: IRail) -> str:
    station = (await irail.stations()).resolve(CHECK_ORIGIN)
    board = await irail.board(station, "departures", None, 1, "en")
    return f"{board.total} trains from {station.name} in the next hour"


async def _trips(irail: IRail) -> str:
    stations = await irail.stations()
    origin, destination = stations.resolve(CHECK_ORIGIN), stations.resolve(CHECK_DESTINATION)
    plan = await irail.trips(origin, destination, "departure", None, 1, "en")
    return f"{plan.total} trips from {origin.name} to {destination.name}"


async def _train(irail: IRail) -> str:
    # Train numbers change with the timetable, so follow one that runs now.
    stations = await irail.stations()
    origin, destination = stations.resolve(CHECK_ORIGIN), stations.resolve(CHECK_DESTINATION)
    plan = await irail.trips(origin, destination, "departure", None, 1, "en")
    trains = [leg.train for trip in plan.trips for leg in trip.legs if leg.train is not None]
    if not trains:
        raise NotFoundError(f"No train from {origin.name} to {destination.name} to follow.")
    run = await irail.train(trains[0], None, "en")
    return f"{run.train} with {len(run.stops)} stops"


async def _disruptions(irail: IRail) -> str:
    return f"{(await irail.disruptions('en')).total} messages"
