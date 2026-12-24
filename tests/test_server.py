import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
import respx
from mcp import Client
from mcp.types import CallToolResult, TextContent

from tests.conftest import mock_irail, mock_stations
from trains_mcp import server as server_module
from trains_mcp.config import IRAIL_BASE_URL, Settings
from trains_mcp.errors import ConfigError
from trains_mcp.log import JsonFormatter, configure_logging
from trains_mcp.server import create_server

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client(respx_mock: respx.MockRouter) -> AsyncIterator[Client]:
    mock_stations(respx_mock)
    async with Client(create_server(Settings()), raise_exceptions=True) as c:
        yield c


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    # Settings caps the rate at iRail's limit, so the limiter would really wait here.
    async def acquire(_self: object) -> None:
        pass

    monkeypatch.setattr(server_module.RateLimiter, "acquire", acquire)


async def call(client: Client, tool: str, **arguments: object) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


def error_text(result: CallToolResult) -> str:
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


async def test_lists_the_tools(client: Client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"find_station", "next_trains", "plan_trip", "follow_train", "disruptions"}
    for tool in tools.values():
        assert tool.description is not None
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is True


async def test_find_station(client: Client) -> None:
    result = await call(client, "find_station", query="Bruxelles-Midi")
    assert result["total"] == 1
    assert result["stations"] == [
        {
            "id": "BE.NMBS.008814001",
            "name": "Brussel-Zuid/Bruxelles-Midi",
            "names": {
                "nl": "Brussel-Zuid",
                "fr": "Bruxelles-Midi",
                "en": "Brussels-South/Brussels-Midi",
            },
            "latitude": 50.835707,
            "longitude": 4.336531,
            "exact": True,
        }
    ]


async def test_find_station_lists_a_city(client: Client) -> None:
    result = await call(client, "find_station", query="Gent", limit=2)
    assert result["total"] > 2
    assert [s["name"] for s in result["stations"]] == ["Gent-Dampoort", "Gent-Sint-Pieters"]
    assert not any(s["exact"] for s in result["stations"])


async def test_next_trains(client: Client, respx_mock: respx.MockRouter) -> None:
    route = mock_irail(respx_mock, "/liveboard", "departures")
    result = await call(client, "next_trains", station="Brussel-Zuid", limit=1)
    assert route.calls.last.request.url.params["id"] == "BE.NMBS.008814001"
    assert "date" not in route.calls.last.request.url.params
    [train] = result["trains"]
    assert train["train"] == "EUR 9340"
    assert train["scheduled"] == "2026-12-24T13:13:00+01:00"


async def test_times_are_sent_as_belgian_time(client: Client, respx_mock: respx.MockRouter) -> None:
    route = mock_irail(respx_mock, "/liveboard", "arrivals")
    await call(
        client,
        "next_trains",
        station="Gent-Sint-Pieters",
        direction="arrivals",
        at="2026-07-01T07:00:00Z",
    )
    params = route.calls.last.request.url.params
    assert (params["date"], params["time"], params["arrdep"]) == ("010726", "0900", "arrival")


@pytest.mark.parametrize(
    ("argument", "fixture", "timesel"),
    [("depart_at", "trips_depart", "departure"), ("arrive_by", "trips_arrive", "arrival")],
)
async def test_plan_trip(
    client: Client, respx_mock: respx.MockRouter, argument: str, fixture: str, timesel: str
) -> None:
    route = mock_irail(respx_mock, "/connections", fixture)
    result = await call(
        client,
        "plan_trip",
        origin="Gand-Saint-Pierre",
        destination="Louvain",
        language="fr",
        limit=1,
        **{argument: "2026-12-28T09:00"},
    )
    params = route.calls.last.request.url.params
    assert (params["timesel"], params["date"], params["time"]) == (timesel, "281226", "0900")
    assert result["origin"] == {"id": "BE.NMBS.008892007", "name": "Gand-Saint-Pierre"}
    assert result["destination"] == {"id": "BE.NMBS.008833001", "name": "Louvain"}
    assert len(result["trips"]) == 1


async def test_follow_train(client: Client, respx_mock: respx.MockRouter) -> None:
    route = mock_irail(respx_mock, "/vehicle", "train_running")
    result = await call(client, "follow_train", train="EC 9250", language="nl")
    assert route.calls.last.request.url.params["lang"] == "nl"
    assert (result["train"], result["status"]) == ("EC 9250", "running")
    assert result["next_stop"]["arrival"] == {
        "scheduled": "2026-12-24T17:16:00+01:00",
        "expected": "2026-12-24T17:16:00+01:00",
        "delay_minutes": 0,
        "cancelled": False,
    }


class TestDisruptions:
    @pytest.fixture(autouse=True)
    def messages(self, respx_mock: respx.MockRouter) -> None:
        mock_irail(respx_mock, "/disturbances", "disturbances")

    async def test_kind(self, client: Client) -> None:
        assert len((await call(client, "disruptions", kind="planned"))["items"]) == 5
        result = await call(client, "disruptions", kind="disturbance")
        assert (result["total"], result["items"]) == (5, [])

    @pytest.mark.parametrize(
        ("station", "titles"),
        [
            # A station, by a name in another language than the message uses
            ("Nijvel", ["Brux.-Midi/Brus.-Zuid - Nivelles / Nijvel"]),
            # A city with two stations
            (
                "Charleroi",
                ["Charleroi-Central - Marchienne-au-Pont", "Tamines - Charleroi-Central"],
            ),
            # Not a station
            ("Retie", []),
        ],
    )
    async def test_station(self, client: Client, station: str, titles: list[str]) -> None:
        result = await call(client, "disruptions", station=station)
        assert [i["title"] for i in result["items"]] == titles
        assert result["total"] == 5


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        ("find_station", {"query": ""}, "query"),
        ("find_station", {"query": "Retie"}, "No station matches 'Retie'"),
        ("next_trains", {"station": "Brussels"}, "can be more than one station"),
        ("next_trains", {"station": "Leuven", "limit": 0}, "limit"),
        ("next_trains", {"station": "Leuven", "at": "2026-12-28"}, "give a date and a time"),
        ("next_trains", {"station": "Leuven", "at": "2027-03-28T02:30"}, "doesn't exist"),
        ("next_trains", {"station": "Leuven", "direction": "both"}, "direction"),
        ("plan_trip", {"origin": "Leuven", "destination": "Louvain"}, "same station"),
        (
            "plan_trip",
            {
                "origin": "Leuven",
                "destination": "Mol",
                "depart_at": "2026-12-28T09:00",
                "arrive_by": "2026-12-28T10:00",
            },
            "not both",
        ),
        ("follow_train", {"train": "S1"}, "'S1' is not a train"),
        ("follow_train", {"train": "IC 2607", "date": "tomorrow"}, "date"),
        ("follow_train", {"train": "IC 2607", "date": "2026-01-05"}, "in the past"),
        ("disruptions", {"language": "es"}, "language"),
    ],
)
async def test_invalid_arguments(
    client: Client, tool: str, arguments: dict[str, object], message: str
) -> None:
    assert message in error_text(await client.call_tool(tool, arguments))


async def test_upstream_failure_is_a_tool_error(
    client: Client, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(f"{IRAIL_BASE_URL}/disturbances").respond(403)
    assert "HTTP 403" in error_text(await client.call_tool("disruptions", {}))


@pytest.mark.usefixtures("restore_logging")
async def test_logs_do_not_say_where_someone_travels(
    client: Client, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO")
    mock_irail(respx_mock, "/connections", "no_trip", status=404)
    result = await client.call_tool("plan_trip", {"origin": "Leuven", "destination": "Mol"})
    assert "from Leuven to Mol" in error_text(result)
    log = capsys.readouterr().err
    assert "tool error" in log
    assert "Leuven" not in log
    assert "008833001" not in log


class TestSettings:
    def test_defaults_stay_below_the_limit(self) -> None:
        settings = Settings.from_env({})
        assert settings.rate_per_sec == 2.0
        assert settings.live_ttl == 30.0

    def test_reads_env_and_ignores_the_rest(self) -> None:
        settings = Settings.from_env({"LOG_LEVEL": "debug", "live_ttl": "1", "PATH": "x"})
        assert settings.log_level == "DEBUG"
        assert settings.live_ttl == 30.0

    @pytest.mark.parametrize("value", ["0", "4", "fast"])
    def test_invalid_rate(self, value: str) -> None:
        with pytest.raises(ConfigError, match="IRAIL_RATE_PER_SEC"):
            Settings.from_env({"IRAIL_RATE_PER_SEC": value})


def test_json_log_lines_carry_extra_fields() -> None:
    record = logging.makeLogRecord(
        {"name": "trains_mcp.test", "levelname": "INFO", "msg": "hello %s", "args": ("you",)}
    )
    record.source = "iRail"
    line = json.loads(JsonFormatter().format(record))
    assert (line["msg"], line["source"], line["level"]) == ("hello you", "iRail", "INFO")


@pytest.mark.usefixtures("restore_logging")
class TestMain:
    @pytest.fixture(autouse=True)
    def started(self, monkeypatch: pytest.MonkeyPatch) -> list[Settings]:
        started: list[Settings] = []

        class FakeServer:
            def __init__(self, settings: Settings) -> None:
                started.append(settings)

            def run(self) -> None:
                pass

        for name in ("IRAIL_RATE_PER_SEC", "LOG_LEVEL"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(server_module, "create_server", FakeServer)
        return started

    def test_logs_to_stderr_only(
        self, started: list[Settings], capsys: pytest.CaptureFixture[str]
    ) -> None:
        server_module.main()
        assert len(started) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert json.loads(output.err)["msg"] == "starting trains-mcp"

    def test_invalid_settings_stop_startup(
        self,
        started: list[Settings],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("IRAIL_RATE_PER_SEC", "fast")
        with pytest.raises(SystemExit) as info:
            server_module.main()
        assert info.value.code == 2
        assert started == []
        assert "IRAIL_RATE_PER_SEC" in capsys.readouterr().err
