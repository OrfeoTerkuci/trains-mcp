"""The iRail API: requests, wire models, and conversion to the tools' output models."""

import asyncio
import html
import logging
import re
from collections.abc import Hashable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx
from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    TypeAdapter,
    ValidationError,
)

from trains_mcp.config import FAR_DATE
from trains_mcp.errors import (
    InvalidInputError,
    NotFoundError,
    UpstreamError,
    UpstreamUnavailableError,
)
from trains_mcp.models import (
    Alert,
    Board,
    BoardTrain,
    Crowding,
    Direction,
    Disruption,
    Disruptions,
    Language,
    Leg,
    Link,
    Station,
    StationNames,
    StationRef,
    Trip,
    TripPlan,
    TripStop,
)
from trains_mcp.stations import StationIndex, normalise
from trains_mcp.times import from_unix
from trains_mcp.upstream.cache import LoadingCache
from trains_mcp.upstream.client import UpstreamClient

logger = logging.getLogger(__name__)

type TimeKind = Literal["departure", "arrival"]

_URL = TypeAdapter(HttpUrl)


class IRail:
    """Answers the tools' questions from iRail, through a cache per kind of data."""

    def __init__(
        self,
        client: UpstreamClient,
        *,
        live_ttl: float,
        disruptions_ttl: float,
        stations_ttl: float,
    ) -> None:
        self._client = client
        self._stations = LoadingCache[StationIndex](stations_ttl, 1, name="stations")
        self._boards = LoadingCache[_Liveboard](live_ttl, name="boards")
        self._trips = LoadingCache[_Connections](live_ttl, name="trips")
        self._disruptions = LoadingCache[_Disturbances](disruptions_ttl, name="disruptions")

    async def aclose(self) -> None:
        await self._client.aclose()

    async def stations(self) -> StationIndex:
        return await self._stations.get_or_load("stations", self._load_stations)

    async def board(
        self,
        station: Station,
        direction: Direction,
        at: datetime | None,
        limit: int,
        language: Language,
    ) -> Board:
        params = {
            "id": station.id,
            "arrdep": "departure" if direction == "departures" else "arrival",
            "lang": language,
            **_date_params(at),
        }
        wire = await self._boards.get_or_load(
            _key(params), lambda: self._get("/liveboard", params, _Liveboard, at)
        )
        listed = wire.departures if direction == "departures" else wire.arrivals
        trains = listed.trains if listed is not None else []
        return Board(
            station=wire.stationinfo.ref(),
            direction=direction,
            as_of=from_unix(wire.timestamp),
            total=len(trains),
            trains=[_board_train(t, direction) for t in trains[:limit]],
        )

    async def trips(
        self,
        origin: Station,
        destination: Station,
        kind: TimeKind,
        at: datetime | None,
        limit: int,
        language: Language,
    ) -> TripPlan:
        if origin.id == destination.id:
            raise InvalidInputError(
                f"Origin and destination are the same station: {origin.name} ({origin.id})."
            )
        params = {
            "from": origin.id,
            "to": destination.id,
            "timesel": kind,
            "lang": language,
            **_date_params(at),
        }
        try:
            wire = await self._trips.get_or_load(
                _key(params), lambda: self._get("/connections", params, _Connections, at)
            )
        except NotFoundError as exc:
            raise NotFoundError(
                f"iRail found no trip from {origin.name} to {destination.name} at that time."
            ) from exc
        if kind == "departure":
            found = sorted(wire.connection, key=lambda c: (c.departure.time, c.arrival.time))
        else:
            found = sorted(wire.connection, key=lambda c: (c.arrival.time, c.departure.time))
        # Someone who has to arrive by a time wants the last trips that make it.
        kept = found[:limit] if kind == "departure" else found[-limit:]
        return TripPlan(
            origin=StationRef(id=origin.id, name=getattr(origin.names, language, origin.name)),
            destination=StationRef(
                id=destination.id, name=getattr(destination.names, language, destination.name)
            ),
            as_of=from_unix(wire.timestamp),
            total=len(found),
            trips=[_trip(c) for c in kept],
        )

    async def disruptions(self, language: Language) -> Disruptions:
        params = {"lang": language}
        wire = await self._disruptions.get_or_load(
            _key(params), lambda: self._get("/disturbances", params, _Disturbances)
        )
        return Disruptions(
            as_of=from_unix(wire.timestamp),
            total=len(wire.disturbance),
            items=[_disruption(d) for d in wire.disturbance],
        )

    async def _load_stations(self) -> StationIndex:
        async def names(language: Language) -> dict[str, _Station]:
            wire = await self._get("/stations", {"lang": language}, _Stations)
            return {s.id: s for s in wire.station}

        nl, fr, en = await asyncio.gather(names("nl"), names("fr"), names("en"))
        if not en:
            raise UpstreamError("iRail returned an empty station list. Try again later.")
        return StationIndex(
            Station(
                id=s.id,
                name=s.standardname,
                names=StationNames(
                    nl=nl[s.id].name if s.id in nl else s.standardname,
                    fr=fr[s.id].name if s.id in fr else s.standardname,
                    en=s.name,
                ),
                latitude=s.latitude,
                longitude=s.longitude,
            )
            for s in en.values()
        )

    async def _get[W: BaseModel](
        self, path: str, params: Mapping[str, str], model: type[W], at: datetime | None = None
    ) -> W:
        try:
            response = await self._client.get(path, {**params, "format": "json"})
        except UpstreamUnavailableError as exc:
            if at is not None and abs(at - datetime.now(UTC)) > FAR_DATE:
                raise UpstreamUnavailableError(
                    f"{exc} The date may be the cause: iRail fails for dates outside the "
                    f"timetable it has, and {at:%Y-%m-%d} is far from today."
                ) from exc
            raise
        if response.status_code == httpx.codes.NOT_FOUND:
            raise NotFoundError("iRail found nothing for this request.")
        if response.is_error:
            raise UpstreamError(
                f"iRail returned HTTP {response.status_code}{_reason(response)}.",
                response.status_code,
            )
        try:
            return model.model_validate_json(response.content)
        except ValidationError as exc:
            problem = exc.errors()[0]
            logger.warning(
                "unexpected response shape",
                extra={"path": path, "loc": problem["loc"], "problem": problem["msg"]},
            )
            raise UpstreamError(
                "iRail sent a response in an unexpected shape. Its API may have changed."
            ) from exc


def about_station(items: Iterable[Disruption], text: str, names: Iterable[str]) -> list[Disruption]:
    """The disruptions whose text mentions ``text`` or one of the station's names."""
    wanted = {normalise(text), *names} - {""}
    return [
        d
        for d in items
        if any(f" {w} " in f" {normalise(f'{d.title} {d.description}')} " for w in wanted)
    ]


def _key(params: Mapping[str, str]) -> Hashable:
    return tuple(sorted(params.items()))


def _date_params(at: datetime | None) -> dict[str, str]:
    return {} if at is None else {"date": f"{at:%d%m%y}", "time": f"{at:%H%M}"}


def _reason(response: httpx.Response) -> str:
    try:
        message = _Error.model_validate_json(response.content).message
    except ValidationError:
        return ""
    return f": {message}"


# What iRail sends. Every number and flag is a string, and unknown fields are ignored.


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _known_crowding(value: object) -> object:
    name = value.get("name") if isinstance(value, dict) else None
    return name if name in ("low", "medium", "high") else None


type _Occupancy = Annotated[Crowding | None, BeforeValidator(_known_crowding)]


class _Error(_Wire):
    message: str


class _Station(_Wire):
    id: str
    name: str
    standardname: str
    longitude: float = Field(validation_alias="locationX")
    latitude: float = Field(validation_alias="locationY")

    def ref(self) -> StationRef:
        return StationRef(id=self.id, name=self.name)


class _Stations(_Wire):
    station: list[_Station]


class _Platform(_Wire):
    name: str
    normal: bool


class _Vehicle(_Wire):
    shortname: str


class _Headsign(_Wire):
    name: str


class _Call(_Wire):
    time: int
    delay: int
    canceled: bool
    platforminfo: _Platform | None = None
    stationinfo: _Station
    occupancy: _Occupancy = None

    @property
    def expected(self) -> int | None:
        return None if self.canceled else self.time + self.delay

    @property
    def platform(self) -> str | None:
        name = self.platforminfo.name if self.platforminfo else ""
        return None if name in ("", "?") else name

    @property
    def platform_changed(self) -> bool:
        return self.platforminfo is not None and not self.platforminfo.normal

    def stop(self) -> TripStop:
        return TripStop(
            station=self.stationinfo.ref(),
            scheduled=from_unix(self.time),
            expected=None if self.expected is None else from_unix(self.expected),
            delay_minutes=_minutes(self.delay),
            cancelled=self.canceled,
            platform=self.platform,
            platform_changed=self.platform_changed,
        )


class _BoardCall(_Call):
    vehicleinfo: _Vehicle
    passed: bool = Field(validation_alias=AliasChoices("left", "arrived"))


class _BoardList(_Wire):
    trains: list[_BoardCall] = Field(
        default=[], validation_alias=AliasChoices("departure", "arrival")
    )


class _Liveboard(_Wire):
    timestamp: int
    stationinfo: _Station
    departures: _BoardList | None = None
    arrivals: _BoardList | None = None


class _LegEnd(_Call):
    vehicleinfo: _Vehicle | None = None
    walking: bool = False
    direction: _Headsign | None = None


class _Via(_Wire):
    arrival: _LegEnd
    departure: _LegEnd


class _Vias(_Wire):
    via: list[_Via] = []


class _Alert(_Wire):
    header: str = ""
    lead: str = ""
    description: str = ""
    start: int | None = Field(default=None, validation_alias="startTime")
    end: int | None = Field(default=None, validation_alias="endTime")


class _Alerts(_Wire):
    alert: list[_Alert] = []


class _Connection(_Wire):
    departure: _LegEnd
    arrival: _LegEnd
    vias: _Vias = _Vias()
    alerts: _Alerts = _Alerts()


class _Connections(_Wire):
    timestamp: int
    connection: list[_Connection]


class _DescriptionLink(_Wire):
    link: str
    text: str = ""


class _DescriptionLinks(_Wire):
    links: list[_DescriptionLink] = Field(default=[], validation_alias="descriptionLink")


class _Disturbance(_Wire):
    title: str
    description: str
    type: str
    link: str = ""
    timestamp: int
    description_links: _DescriptionLinks = Field(
        default=_DescriptionLinks(), validation_alias="descriptionLinks"
    )


class _Disturbances(_Wire):
    timestamp: int
    disturbance: list[_Disturbance]


def _minutes(seconds: int) -> int:
    return seconds // 60


def _board_train(call: _BoardCall, direction: Direction) -> BoardTrain:
    other_end = call.stationinfo.name
    return BoardTrain(
        train=call.vehicleinfo.shortname,
        destination=other_end if direction == "departures" else None,
        origin=other_end if direction == "arrivals" else None,
        passed=call.passed,
        crowding=call.occupancy,
        **call.stop().model_dump(exclude={"station"}),
    )


def _trip(wire: _Connection) -> Trip:
    # iRail nests the changes between the first departure and the last arrival.
    departures = [wire.departure, *(v.departure for v in wire.vias.via)]
    arrivals = [*(v.arrival for v in wire.vias.via), wire.arrival]
    transfers = [None, *(_transfer(a, d) for a, d in zip(arrivals, departures[1:], strict=False))]
    legs = [_leg(d, a, t) for d, a, t in zip(departures, arrivals, transfers, strict=True)]
    return Trip(
        departure=legs[0].departure,
        arrival=legs[-1].arrival,
        duration_minutes=_minutes(wire.arrival.time - wire.departure.time),
        changes=max(sum(not leg.walking for leg in legs) - 1, 0),
        cancelled=any(leg.departure.cancelled or leg.arrival.cancelled for leg in legs),
        legs=legs,
        alerts=[_alert(a) for a in wire.alerts.alert],
    )


def _transfer(arrival: _LegEnd, departure: _LegEnd) -> int | None:
    if arrival.expected is None or departure.expected is None:
        return None
    return _minutes(departure.expected - arrival.expected)


def _leg(departure: _LegEnd, arrival: _LegEnd, transfer_minutes: int | None) -> Leg:
    walking = departure.walking
    vehicle = departure.vehicleinfo
    return Leg(
        walking=walking,
        train=None if walking or vehicle is None else vehicle.shortname,
        towards=None if walking or departure.direction is None else departure.direction.name,
        departure=departure.stop(),
        arrival=arrival.stop(),
        crowding=departure.occupancy,
        transfer_minutes=transfer_minutes,
    )


def _alert(wire: _Alert) -> Alert:
    return Alert(
        title=_plain_text(wire.header),
        text=_plain_text(wire.description or wire.lead),
        starts_at=None if wire.start is None else from_unix(wire.start),
        ends_at=None if wire.end is None else from_unix(wire.end),
    )


def _disruption(wire: _Disturbance) -> Disruption:
    links: dict[str, str] = {}
    for link in wire.description_links.links:
        links.setdefault(link.link.strip(), link.text.strip())
    if wire.link:
        links.setdefault(wire.link.strip(), "")
    return Disruption(
        kind="planned" if wire.type == "planned" else "disturbance",
        title=_plain_text(wire.title),
        description=_plain_text(wire.description),
        published_at=from_unix(wire.timestamp),
        links=[
            Link(text=text or "Read more", url=url)
            for raw, text in links.items()
            if (url := _valid_url(raw)) is not None
        ],
    )


def _valid_url(raw: str) -> HttpUrl | None:
    try:
        return _URL.validate_python(raw)
    except ValidationError:
        return None


def _plain_text(text: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>", "\n", text, flags=re.IGNORECASE)
    return html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text)).strip()
