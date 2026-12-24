from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
import respx

from tests.conftest import FakeClock, mock_irail, mock_stations, read_fixture
from trains_mcp.config import BRUSSELS, IRAIL_BASE_URL
from trains_mcp.errors import (
    InvalidInputError,
    NotFoundError,
    UpstreamError,
    UpstreamUnavailableError,
)
from trains_mcp.irail import IRail
from trains_mcp.models import Station, StationNames
from trains_mcp.times import today
from trains_mcp.upstream.client import UpstreamClient

pytestmark = pytest.mark.anyio

MONDAY_9 = datetime(2026, 12, 28, 9, tzinfo=BRUSSELS)


def station(number: str, name: str) -> Station:
    names = StationNames(nl=name, fr=name, en=name)
    return Station(id=f"BE.NMBS.{number}", name=name, names=names, latitude=0, longitude=0)


GENT = station("008892007", "Gent-Sint-Pieters")
LEUVEN = station("008833001", "Leuven")
SOUTH = station("008814001", "Brussel-Zuid/Bruxelles-Midi")


@pytest.fixture
async def irail(clock: FakeClock) -> AsyncIterator[IRail]:
    client = UpstreamClient("iRail", base_url=IRAIL_BASE_URL, sleep=clock.sleep)
    api = IRail(client, live_ttl=30, disruptions_ttl=300, stations_ttl=3600)
    yield api
    await api.aclose()


class TestStations:
    async def test_combines_the_languages(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        routes = mock_stations(respx_mock)
        index = await irail.stations()
        assert len(index) == 715
        south = index.resolve(SOUTH.id)
        assert south.names == StationNames(
            nl="Brussel-Zuid", fr="Bruxelles-Midi", en="Brussels-South/Brussels-Midi"
        )
        assert (south.latitude, south.longitude) == (50.835707, 4.336531)
        assert await irail.stations() is index
        assert [r.call_count for r in routes] == [1, 1, 1]

    async def test_an_empty_list_is_an_error(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/stations").respond(200, json={"station": []})
        with pytest.raises(UpstreamError, match="empty station list"):
            await irail.stations()


class TestBoard:
    async def test_departures(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        route = mock_irail(respx_mock, "/liveboard", "departures")
        board = await irail.board(SOUTH, "departures", None, 5, "en")
        params = route.calls.last.request.url.params
        assert dict(params) == {
            "id": SOUTH.id,
            "arrdep": "departure",
            "lang": "en",
            "format": "json",
        }
        assert board.station.name == "Brussels-South/Brussels-Midi"
        assert board.as_of.isoformat() == "2026-12-24T13:19:00+01:00"
        assert (board.total, len(board.trains)) == (7, 5)

        late = board.trains[4]
        assert (late.train, late.destination, late.origin) == (
            "IC 2234",
            "Ghent-Sint-Pieters",
            None,
        )
        assert late.scheduled.isoformat() == "2026-12-24T13:24:00+01:00"
        assert late.expected is not None
        assert late.expected.isoformat() == "2026-12-24T13:25:00+01:00"
        assert (late.delay_minutes, late.cancelled, late.passed) == (1, False, False)
        assert (late.platform, late.platform_changed, late.crowding) == ("13", True, "low")
        assert board.trains[0].crowding is None

    async def test_arrivals(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        route = mock_irail(respx_mock, "/liveboard", "arrivals")
        board = await irail.board(GENT, "arrivals", MONDAY_9, 10, "nl")
        params = route.calls.last.request.url.params
        assert (params["arrdep"], params["date"], params["time"]) == ("arrival", "281226", "0900")
        assert (board.trains[0].origin, board.trains[0].destination) == ("Oostende", None)

    async def test_cancelled_train_and_unknown_platform(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        data = read_fixture("departures")
        train = data["departures"]["departure"][4]
        train["canceled"] = train["left"] = "1"
        train["platforminfo"]["name"] = "?"
        respx_mock.get(f"{IRAIL_BASE_URL}/liveboard").respond(200, json=data)
        cancelled = (await irail.board(SOUTH, "departures", None, 10, "en")).trains[4]
        assert cancelled.cancelled
        assert cancelled.expected is None
        assert cancelled.passed
        assert cancelled.platform is None

    async def test_no_trains(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        mock_irail(respx_mock, "/liveboard", "empty_board")
        board = await irail.board(SOUTH, "departures", None, 10, "en")
        assert (board.total, board.trains) == (0, [])

    async def test_the_cache_serves_any_limit_but_one_direction(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        route = mock_irail(respx_mock, "/liveboard", "departures")
        for limit in (1, 5):
            board = await irail.board(SOUTH, "departures", None, limit, "en")
            assert len(board.trains) == limit
        assert route.call_count == 1
        await irail.board(SOUTH, "arrivals", None, 5, "en")
        assert route.call_count == 2


class TestTrips:
    async def test_direct(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        route = mock_irail(respx_mock, "/connections", "trips_depart")
        plan = await irail.trips(GENT, LEUVEN, "departure", MONDAY_9, 2, "en")
        params = route.calls.last.request.url.params
        assert (params["from"], params["to"], params["timesel"]) == (
            GENT.id,
            LEUVEN.id,
            "departure",
        )
        assert (plan.total, len(plan.trips)) == (6, 2)
        first = plan.trips[0]
        assert first.departure.scheduled == MONDAY_9
        assert first.arrival.scheduled == MONDAY_9 + timedelta(minutes=64)
        assert (first.duration_minutes, first.changes, first.cancelled) == (64, 0, False)
        [leg] = first.legs
        assert (leg.train, leg.walking, leg.transfer_minutes) == ("IC 1508", False, None)

    async def test_arrive_by_keeps_the_latest(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        mock_irail(respx_mock, "/connections", "trips_arrive")
        plan = await irail.trips(GENT, LEUVEN, "arrival", MONDAY_9, 2, "en")
        arrivals = [f"{t.arrival.scheduled:%H:%M}" for t in plan.trips]
        assert arrivals == ["08:51", "08:55"]

    @staticmethod
    def with_change() -> tuple[dict[str, Any], dict[str, Any]]:
        """A response with one trip, which changes in Brussels, and that trip."""
        data = read_fixture("trips_arrive")
        [trip] = [c for c in data["connection"] if "vias" in c]
        return {**data, "connection": [trip]}, trip

    async def test_change(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        data, _ = self.with_change()
        respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(200, json=data)
        [trip] = (await irail.trips(GENT, LEUVEN, "arrival", MONDAY_9, 5, "en")).trips
        assert trip.changes == 1
        assert [(leg.train, leg.towards) for leg in trip.legs] == [
            ("P 7002", "Schaarbeek/Schaerbeek"),
            ("IC 3607", "Genk"),
        ]
        first, second = trip.legs
        assert first.arrival.station == second.departure.station
        assert second.transfer_minutes == 9
        assert (trip.departure, trip.arrival) == (first.departure, second.arrival)

    async def test_delay_that_breaks_the_change(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        data, wire = self.with_change()
        wire["vias"]["via"][0]["arrival"]["delay"] = "660"
        respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(200, json=data)
        [trip] = (await irail.trips(GENT, LEUVEN, "arrival", MONDAY_9, 5, "en")).trips
        assert trip.legs[1].transfer_minutes == -2
        assert not trip.cancelled

    async def test_cancelled_leg(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        data, wire = self.with_change()
        wire["vias"]["via"][0]["departure"]["canceled"] = "1"
        respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(200, json=data)
        [trip] = (await irail.trips(GENT, LEUVEN, "arrival", MONDAY_9, 5, "en")).trips
        assert trip.cancelled
        assert trip.legs[1].transfer_minutes is None

    async def test_walking_leg(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        data, wire = self.with_change()
        wire["vias"]["via"][0]["departure"]["walking"] = "1"
        wire["arrival"]["walking"] = "1"
        respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(200, json=data)
        [trip] = (await irail.trips(GENT, LEUVEN, "arrival", MONDAY_9, 5, "en")).trips
        assert trip.changes == 0
        walk = trip.legs[1]
        assert (walk.walking, walk.train, walk.towards) == (True, None, None)

    async def test_alert(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        mock_irail(respx_mock, "/connections", "trips_alert")
        [trip] = (await irail.trips(GENT, SOUTH, "departure", None, 5, "en")).trips
        [alert] = trip.alerts
        assert alert.title == "Charleroi-Central - Marchienne-au-Pont"
        assert alert.text.startswith("During the weekend of 6-7/02")
        assert alert.starts_at is not None
        assert alert.starts_at.isoformat() == "2027-02-06T03:00:00+01:00"

    async def test_same_station(self, irail: IRail) -> None:
        with pytest.raises(InvalidInputError, match="same station"):
            await irail.trips(GENT, GENT, "departure", None, 5, "en")

    async def test_no_trip(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        mock_irail(respx_mock, "/connections", "no_trip", status=404)
        with pytest.raises(NotFoundError, match="no trip from Gent-Sint-Pieters to Leuven"):
            await irail.trips(GENT, LEUVEN, "departure", None, 5, "en")


class TestTrain:
    async def test_standing_at_a_station(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        route = mock_irail(respx_mock, "/vehicle", "train_running")
        run = await irail.train("EC 9250", None, "en")
        assert dict(route.calls.last.request.url.params) == {
            "id": "9250",
            "lang": "en",
            "format": "json",
        }
        assert (run.train, run.live, run.status) == ("EC 9250", True, "running")
        assert run.as_of.isoformat() == "2026-12-24T17:03:16+01:00"
        assert len(run.stops) == 10
        progress = [s.progress for s in run.stops]
        assert progress == ["departed", "departed", "arrived", *["upcoming"] * 7]
        assert (run.last_stop, run.next_stop) == (run.stops[2], run.stops[3])

        first, last = run.stops[0], run.stops[-1]
        assert (first.station.name, first.arrival, first.platform) == ("Rotterdam CS", None, None)
        assert (last.station.id, last.departure) == ("BE.NMBS.008814001", None)
        brussels_north = run.stops[7]
        assert brussels_north.arrival is not None
        assert brussels_north.departure is not None
        assert brussels_north.arrival.scheduled.isoformat() == "2026-12-24T18:05:00+01:00"
        assert brussels_north.arrival.expected is not None
        assert brussels_north.arrival.expected.isoformat() == "2026-12-24T18:06:00+01:00"
        assert brussels_north.arrival.delay_minutes == 1
        assert brussels_north.departure.delay_minutes == 0
        assert (brussels_north.platform, brussels_north.platform_changed) == ("9", False)

    async def test_between_stations(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        data = read_fixture("train_running")
        data["stops"]["stop"][2]["left"] = "1"
        respx_mock.get(f"{IRAIL_BASE_URL}/vehicle").respond(200, json=data)
        run = await irail.train("EC 9250", None, "en")
        assert run.last_stop is not None
        assert run.last_stop.progress == "departed"
        assert run.next_stop == run.stops[3]

    @pytest.mark.parametrize("arrived", ["0", "1"])
    async def test_not_departed(
        self, irail: IRail, respx_mock: respx.MockRouter, arrived: str
    ) -> None:
        data = read_fixture("train_running")
        for stop in data["stops"]["stop"]:
            stop["arrived"] = stop["left"] = "0"
        data["stops"]["stop"][0]["arrived"] = arrived
        respx_mock.get(f"{IRAIL_BASE_URL}/vehicle").respond(200, json=data)
        run = await irail.train("EC 9250", None, "en")
        assert (run.status, run.last_stop, run.next_stop) == ("not_departed", None, run.stops[0])

    async def test_cancelled_stops_do_not_count_as_passed(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        mock_irail(respx_mock, "/vehicle", "train_part_cancelled")
        run = await irail.train("S10 2066", None, "en")
        assert [s.progress for s in run.stops] == [None] * 3 + ["departed"] * 4 + ["arrived"]
        cancelled = run.stops[2].departure
        assert cancelled is not None
        assert (cancelled.cancelled, cancelled.expected) == (True, None)
        assert (run.stops[2].platform, run.stops[2].platform_changed) == ("9", True)
        assert (run.status, run.last_stop, run.next_stop) == ("arrived", run.stops[-1], None)

    async def test_a_run_that_ends_early(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        data = read_fixture("train_running")
        stops = data["stops"]["stop"]
        stops[4]["departureCanceled"] = "1"
        for stop in stops[5:]:
            stop["arrivalCanceled"] = stop["departureCanceled"] = "1"
        for stop in stops[:5]:
            stop["arrived"] = "1"
        respx_mock.get(f"{IRAIL_BASE_URL}/vehicle").respond(200, json=data)
        run = await irail.train("EC 9250", None, "en")
        assert (run.status, run.last_stop, run.next_stop) == ("arrived", run.stops[4], None)
        assert [s.progress for s in run.stops[3:6]] == ["departed", "arrived", None]

    async def test_a_train_that_serves_one_stop_is_cancelled(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        mock_irail(respx_mock, "/vehicle", "train_cut_off")
        run = await irail.train("EUR 9363", None, "en")
        assert (run.status, run.last_stop, run.next_stop) == ("cancelled", None, None)

    async def test_fully_cancelled(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        data = read_fixture("train_running")
        for stop in data["stops"]["stop"]:
            stop["arrivalCanceled"] = stop["departureCanceled"] = "1"
        respx_mock.get(f"{IRAIL_BASE_URL}/vehicle").respond(200, json=data)
        run = await irail.train("EC 9250", None, "en")
        assert run.status == "cancelled"
        assert {s.progress for s in run.stops} == {None}

    async def test_finished_train_without_marked_stops(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        mock_irail(respx_mock, "/vehicle", "train_finished")
        run = await irail.train("IC 3630", None, "en")
        assert (run.status, run.last_stop, run.next_stop) == ("arrived", run.stops[-1], None)

    async def test_another_day_is_only_the_timetable(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        route = mock_irail(respx_mock, "/vehicle", "train_other_day")
        day = today() + timedelta(days=4)
        run = await irail.train("IC 3638", day, "en")
        assert route.calls.last.request.url.params["date"] == f"{day:%d%m%y}"
        assert (run.live, run.status, run.last_stop, run.next_stop) == (
            False,
            "scheduled",
            None,
            None,
        )
        assert {s.progress for s in run.stops} == {None}

    async def test_the_date_of_today_is_live(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        route = mock_irail(respx_mock, "/vehicle", "train_running")
        assert (await irail.train("EC 9250", today(), "en")).live
        assert "date" not in route.calls.last.request.url.params

    async def test_a_past_day(self, irail: IRail) -> None:
        with pytest.raises(InvalidInputError, match="in the past"):
            await irail.train("IC 3638", today() - timedelta(days=1), "en")

    @pytest.mark.parametrize(
        ("name", "sent"),
        [
            ("IC 2607", "2607"),
            (" ic  2607 ", "2607"),
            ("2607", "2607"),
            ("L 2778", "2778"),
            ("S10 2067", "2067"),
            ("S51-766", "766"),
            ("train IC2607", "IC2607"),
            ("s53687", "S53687"),
            ("S3218650", "S3218650"),
            ("BE.NMBS.S102067", "S102067"),
        ],
    )
    async def test_names(
        self, irail: IRail, respx_mock: respx.MockRouter, name: str, sent: str
    ) -> None:
        route = mock_irail(respx_mock, "/vehicle", "train_running")
        await irail.train(name, None, "en")
        assert route.calls.last.request.url.params["id"] == sent

    @pytest.mark.parametrize("name", ["Leuven", "IC", "S1", "s10", "BE.NMBS.008892007", " "])
    async def test_not_a_train_name(self, irail: IRail, name: str) -> None:
        with pytest.raises(InvalidInputError, match="is not a train"):
            await irail.train(name, None, "en")

    async def test_a_train_that_irail_fails_on(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/vehicle").respond(500)
        with pytest.raises(UpstreamUnavailableError, match=r"HTTP 500 .* use next_trains"):
            await irail.train("S9 3265", None, "en")

    async def test_unknown_train(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        mock_irail(respx_mock, "/vehicle", "unknown_train", status=404)
        with pytest.raises(NotFoundError, match=r"no train 'IC 999999' today\. Check the number"):
            await irail.train("IC 999999", None, "en")
        day = today() + timedelta(days=1)
        with pytest.raises(NotFoundError, match=f"on {day}, or doesn't have the timetable"):
            await irail.train("IC 999999", day, "en")


class TestDisruptions:
    async def test_planned_works(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        mock_irail(respx_mock, "/disturbances", "disturbances")
        result = await irail.disruptions("en")
        assert result.total == len(result.items) == 5
        item = result.items[1]
        assert (item.kind, item.title) == ("planned", "Tamines - Charleroi-Central")
        assert item.published_at.utcoffset() == timedelta(hours=1)
        # The main link repeats the first one, and iRail leaves spaces around some.
        assert [str(link.url) for link in item.links] == [
            "https://www.belgiantrain.be/fr/support/faq/faq-routes-schedules/faq-bus",
            "https://www.belgiantrain.be/nl/support/faq/faq-routes-schedules/faq-bus",
        ]

    async def test_disturbance_with_html_and_a_broken_link(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        data = read_fixture("disturbances")
        data["disturbance"] = [
            {
                "title": "Halle: signalling &amp; points",
                "description": "Delays.<br/>Trains run < 1 per <b>hour</b>.",
                "type": "disturbance",
                "link": "not a link",
                "timestamp": "1798114756",
            }
        ]
        respx_mock.get(f"{IRAIL_BASE_URL}/disturbances").respond(200, json=data)
        [item] = (await irail.disruptions("en")).items
        assert item.kind == "disturbance"
        assert item.title == "Halle: signalling & points"
        assert item.description == "Delays.\nTrains run < 1 per hour."
        assert item.links == []


class TestFailures:
    async def test_reason_from_irail(self, irail: IRail, respx_mock: respx.MockRouter) -> None:
        mock_irail(respx_mock, "/liveboard", "unknown_station", status=400)
        with pytest.raises(UpstreamError, match="HTTP 400: Invalid request, value"):
            await irail.board(SOUTH, "departures", None, 5, "en")

    async def test_error_without_a_json_body(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/liveboard").respond(403, text="<html>")
        with pytest.raises(UpstreamError, match=r"HTTP 403\.$"):
            await irail.board(SOUTH, "departures", None, 5, "en")

    @pytest.mark.parametrize("content", [b"<html>", b'{"timestamp": "1798114756"}'])
    async def test_unexpected_shape(
        self, irail: IRail, respx_mock: respx.MockRouter, content: bytes
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(200, content=content)
        with pytest.raises(UpstreamError, match="unexpected shape"):
            await irail.trips(GENT, LEUVEN, "departure", None, 5, "en")

    async def test_a_far_date_is_named_as_a_possible_cause(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        route = respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(504)
        now = datetime.now(BRUSSELS)
        with pytest.raises(UpstreamUnavailableError, match="The date may be the cause"):
            await irail.trips(GENT, LEUVEN, "departure", now + timedelta(days=700), 5, "en")
        assert route.call_count == 3
        with pytest.raises(UpstreamUnavailableError) as info:
            await irail.trips(GENT, LEUVEN, "departure", now, 5, "en")
        assert "date" not in str(info.value)

    async def test_failures_are_not_cached(
        self, irail: IRail, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/liveboard").mock(
            side_effect=[
                httpx.Response(403),
                httpx.Response(200, json=read_fixture("departures")),
            ]
        )
        with pytest.raises(UpstreamError):
            await irail.board(SOUTH, "departures", None, 5, "en")
        assert (await irail.board(SOUTH, "departures", None, 5, "en")).total == 7
