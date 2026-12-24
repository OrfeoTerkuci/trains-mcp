"""The data the tools return.

These models are strict (frozen, no extra fields, aware datetimes, real URLs).
``irail.py`` has its own lenient wire models for what iRail sends and converts
to these, so anything that reaches a tool has been validated.
"""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl

type Language = Literal["en", "nl", "fr", "de"]

type Direction = Literal["departures", "arrivals"]

type Crowding = Literal["low", "medium", "high"]

type TrainStatus = Literal["scheduled", "not_departed", "running", "arrived", "cancelled"]

type Progress = Literal["upcoming", "arrived", "departed"]

type DisruptionKind = Literal["disturbance", "planned"]


class OutputModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class StationRef(OutputModel):
    id: str = Field(description="Pass to the other tools instead of a name.")
    name: str


class StationNames(OutputModel):
    nl: str
    fr: str
    en: str


class Station(StationRef):
    names: StationNames
    latitude: float
    longitude: float


class StationMatch(Station):
    exact: bool = Field(description="True if the query is one of the station's full names.")


class StationMatches(OutputModel):
    query: str
    total: int = Field(description="Number of matching stations, also those past the limit.")
    stations: list[StationMatch] = Field(description="Best match first.")


class StopTime(OutputModel):
    scheduled: AwareDatetime
    expected: AwareDatetime | None = Field(
        description="Scheduled time plus the current delay; None if cancelled."
    )
    delay_minutes: int
    cancelled: bool


class Stop(StopTime):
    """When and where a train calls at a station."""

    platform: str | None = Field(description="None if not known yet.")
    platform_changed: bool = Field(description="True if this isn't the usual platform.")


class BoardTrain(Stop):
    train: str = Field(description="Type and number, e.g. IC 433.")
    destination: str | None = Field(default=None, description="Set for departures.")
    origin: str | None = Field(default=None, description="Set for arrivals.")
    passed: bool = Field(description="True once the train has left (or arrived, for arrivals).")
    crowding: Crowding | None = Field(default=None, description="Expected; None if unknown.")


class Board(OutputModel):
    station: StationRef
    direction: Direction
    as_of: AwareDatetime = Field(description="When iRail produced this data.")
    total: int = Field(
        description=(
            "Trains iRail returned, also those past the limit: the next hour, or about 50 trains "
            "if a time was given."
        )
    )
    trains: list[BoardTrain]


class TripStop(Stop):
    station: StationRef


class Leg(OutputModel):
    walking: bool = Field(description="True if this part is on foot, between two stations.")
    train: str | None = Field(description="Type and number, e.g. IC 433; None when walking.")
    towards: str | None = Field(description="Where the train is headed, as shown on it.")
    departure: TripStop
    arrival: TripStop
    crowding: Crowding | None = Field(default=None, description="Expected; None if unknown.")
    transfer_minutes: int | None = Field(
        default=None,
        description=(
            "Time to change before this leg, with the current delays. Negative means it's missed. "
            "None for the first leg, or if a train is cancelled."
        ),
    )


class Alert(OutputModel):
    title: str
    text: str
    starts_at: AwareDatetime | None
    ends_at: AwareDatetime | None


class Trip(OutputModel):
    departure: TripStop
    arrival: TripStop
    duration_minutes: int = Field(description="According to the timetable, without delays.")
    changes: int
    cancelled: bool = Field(description="True if any part is cancelled, so the trip can't be made.")
    legs: list[Leg]
    alerts: list[Alert]


class TripPlan(OutputModel):
    origin: StationRef
    destination: StationRef
    as_of: AwareDatetime = Field(description="When iRail produced this data.")
    total: int = Field(description="Trips iRail returned, also those past the limit.")
    trips: list[Trip] = Field(description="Earliest first.")


class TrainStop(OutputModel):
    station: StationRef
    arrival: StopTime | None = Field(description="None at the first stop.")
    departure: StopTime | None = Field(description="None at the last stop.")
    platform: str | None = Field(description="None if not known yet.")
    platform_changed: bool = Field(description="True if this isn't the usual platform.")
    extra: bool = Field(description="True if this stop isn't in the train's normal timetable.")
    progress: Progress | None = Field(
        description=(
            "arrived means it's standing there, or that its run ended there. None if the stop is "
            "cancelled, or the data isn't live."
        )
    )


class TrainRun(OutputModel):
    train: str = Field(description="Type and number, e.g. IC 433.")
    as_of: AwareDatetime = Field(description="When iRail produced this data.")
    live: bool = Field(
        description=(
            "False for another day than today: that is only the timetable, so a delay of 0 doesn't "
            "mean the train will be on time."
        )
    )
    status: TrainStatus = Field(
        description="scheduled for another day than today. cancelled if it doesn't run at all."
    )
    last_stop: TrainStop | None = Field(
        description=(
            "The last stop it reached. Where the train is after that isn't known. None if it "
            "hasn't departed, is cancelled, or the data isn't live."
        )
    )
    next_stop: TrainStop | None = Field(
        description=(
            "The next stop it will make. None if it has arrived, is cancelled, or the data isn't "
            "live."
        )
    )
    stops: list[TrainStop] = Field(description="All stops in order, also the cancelled ones.")


class Link(OutputModel):
    text: str
    url: HttpUrl


class Disruption(OutputModel):
    kind: DisruptionKind = Field(
        description="disturbance for a current problem, planned for engineering works."
    )
    title: str
    description: str
    published_at: AwareDatetime
    links: list[Link]


class Disruptions(OutputModel):
    as_of: AwareDatetime = Field(description="When iRail produced this data.")
    total: int = Field(description="All current messages, before filtering.")
    items: list[Disruption]
