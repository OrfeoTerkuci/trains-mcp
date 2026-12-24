import sys

import pytest
import respx

from tests.conftest import mock_irail, mock_stations
from trains_mcp import cli, server
from trains_mcp.config import IRAIL_BASE_URL

pytestmark = pytest.mark.usefixtures("restore_logging")


@pytest.fixture(autouse=True)
def _no_environment_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("IRAIL_RATE_PER_SEC", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)

    async def acquire(_self: object) -> None:
        pass

    monkeypatch.setattr(server.RateLimiter, "acquire", acquire)


def test_no_arguments_starts_the_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(server, "main", lambda: calls.append("started"))
    monkeypatch.setattr(sys, "argv", ["trains-mcp"])
    assert cli.main() == 0
    assert calls == ["started"]
    assert capsys.readouterr().out == ""


def test_invalid_settings_are_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("IRAIL_RATE_PER_SEC", "fast")
    assert cli.main(["check"]) == 1
    assert "IRAIL_RATE_PER_SEC" in capsys.readouterr().err


class TestCheck:
    @pytest.fixture(autouse=True)
    def irail(self, respx_mock: respx.MockRouter) -> None:
        mock_stations(respx_mock)
        mock_irail(respx_mock, "/liveboard", "departures")
        mock_irail(respx_mock, "/connections", "trips_depart")
        mock_irail(respx_mock, "/vehicle", "train_running")
        mock_irail(respx_mock, "/disturbances", "disturbances")

    def test_all_work(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["check"]) == 0
        assert sorted(capsys.readouterr().out.splitlines()) == [
            "[ ok ] departures: 7 trains from Gent-Sint-Pieters in the next hour",
            "[ ok ] disruptions: 5 messages",
            "[ ok ] stations: 715 stations",
            "[ ok ] train: EC 9250 with 10 stops",
            "[ ok ] trips: 6 trips from Gent-Sint-Pieters to Brussel-Centraal/Bruxelles-Central",
        ]

    def test_one_failure_does_not_hide_the_others(
        self, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/disturbances").respond(403)
        assert cli.main(["check"]) == 1
        output = capsys.readouterr().out
        assert "[fail] disruptions: iRail returned HTTP 403." in output
        assert output.count("[ ok ]") == 4

    def test_no_train_to_follow(
        self, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(
            200, json={"timestamp": "1798114756", "connection": []}
        )
        assert cli.main(["check"]) == 1
        assert "[fail] train: No train from Gent-Sint-Pieters" in capsys.readouterr().out
