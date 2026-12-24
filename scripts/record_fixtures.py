"""Record test fixtures from the live iRail API.

    uv run python scripts/record_fixtures.py

Responses are trimmed to what the tests need, but values are never changed. The tests check
exact times and trains, so they need an update after recording again.
"""

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from trains_mcp.config import BRUSSELS, IRAIL_BASE_URL, USER_AGENT

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
PAUSE_SECONDS = 1

GENT = "BE.NMBS.008892007"
LEUVEN = "BE.NMBS.008833001"
BRUSSELS_SOUTH = "BE.NMBS.008814001"
CHARLEROI = "BE.NMBS.008872009"
S_HERTOGENBOSCH = "BE.NMBS.008400319"

# A day with engineering works between Charleroi and Brussels, so that the trips carry an alert.
# To record again, pick a date and a route from the current disturbances.
WORKS_DATE = "060227"

# Trains in each state the tests need, with the stops to keep. To record again, look for
# trains in the same state on the station boards.
TRAINS = {
    "train_running": ("EC 9250", slice(None)),  # standing at a station
    "train_part_cancelled": ("S10 2066", slice(11, 19)),  # the first stops are cancelled
    "train_cut_off": ("EUR 9363", slice(None)),  # all stops but the first are cancelled
    "train_finished": ("IC 3630", slice(4)),  # arrived over five hours ago
}


def get(client: httpx.Client, path: str, **params: str) -> httpx.Response:
    time.sleep(PAUSE_SECONDS)
    return client.get(f"{IRAIL_BASE_URL}{path}", params={"format": "json", "lang": "en", **params})


def ok(response: httpx.Response) -> dict[str, Any]:
    response.raise_for_status()
    return response.json()


def next_monday() -> str:
    today = datetime.now(BRUSSELS)
    return f"{today + timedelta(days=7 - today.weekday()):%d%m%y}"


def record(client: httpx.Client) -> None:
    for lang in ("nl", "fr", "en"):
        data = ok(get(client, "/stations", lang=lang))
        for station in data["station"]:
            del station["@id"]
        write(f"stations_{lang}.json", data, one_line_items="station")

    board = ok(get(client, "/liveboard", id=BRUSSELS_SOUTH))
    trains = board["departures"]["departure"]
    unusual = [t for t in trains if t["platforminfo"]["normal"] == "0" or t["delay"] != "0"]
    kept = {t["id"] for t in (*trains[:4], *unusual[:4])}
    board["departures"]["departure"] = [t for t in trains if t["id"] in kept]
    write("departures.json", board)

    board = ok(get(client, "/liveboard", id=GENT, arrdep="arrival"))
    board["arrivals"]["arrival"] = board["arrivals"]["arrival"][:4]
    write("arrivals.json", board)

    write("empty_board.json", ok(get(client, "/liveboard", id=S_HERTOGENBOSCH)))

    monday = {"date": next_monday(), "time": "0900"}
    trip = {"from": GENT, "to": LEUVEN, **monday}
    write("trips_depart.json", ok(get(client, "/connections", **trip)))
    write("trips_arrive.json", ok(get(client, "/connections", **trip, timesel="arrival")))

    works = ok(
        get(
            client,
            "/connections",
            **{"from": CHARLEROI, "to": BRUSSELS_SOUTH, "date": WORKS_DATE, "time": "1000"},
        )
    )
    works["connection"] = works["connection"][:1]
    write("trips_alert.json", works)

    for name, (train, kept_stops) in TRAINS.items():
        write_train(name, ok(get(client, "/vehicle", id=train)), kept_stops)
    timetable = ok(get(client, "/vehicle", id="IC 3638", date=monday["date"]))
    write_train("train_other_day", timetable, slice(3))
    write("unknown_train.json", get(client, "/vehicle", id="IC 999999").json())

    write("disturbances.json", ok(get(client, "/disturbances")))
    write("no_trip.json", get(client, "/connections", **{**trip, "to": S_HERTOGENBOSCH}).json())
    write("unknown_station.json", get(client, "/liveboard", id="BE.NMBS.009999999").json())


def write_train(name: str, data: dict[str, Any], kept_stops: slice) -> None:
    data["stops"]["stop"] = data["stops"]["stop"][kept_stops]
    write(f"{name}.json", data)


def write(name: str, data: dict[str, Any], *, one_line_items: str | None = None) -> None:
    if one_line_items is None:
        text = json.dumps(data, indent=1, ensure_ascii=False)
    else:
        items = data.pop(one_line_items)
        lines = ",\n".join(json.dumps(item, ensure_ascii=False) for item in items)
        head = json.dumps(data, ensure_ascii=False)[:-1]
        text = f'{head}, "{one_line_items}": [\n{lines}\n]}}'
    (FIXTURES / name).write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"wrote tests/fixtures/{name}")


def main() -> int:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=15) as client:
        record(client)
    return 0


if __name__ == "__main__":
    sys.exit(main())
