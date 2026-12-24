# trains-mcp

[![CI](https://github.com/OrfeoTerkuci/trains-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/OrfeoTerkuci/trains-mcp/actions/workflows/ci.yml)

An [MCP](https://modelcontextprotocol.io) server that gives an AI assistant live information about
Belgian trains: stations, departures and arrivals, trips between two stations, one train with all
its stops, and disruptions. The data comes from the free [iRail](https://irail.be) API. You don't
need a key.

- **Names in three languages.** "Bruxelles-Midi", "Brussel-Zuid" and "Brussels South" are the same
  station, and a small typo is fine. If a name fits several stations, the server lists them instead
  of guessing.
- **Live.** Every train has its scheduled time, its expected time, the delay, the platform, and
  whether it's cancelled.
- **Clear times.** Times are Belgian local time and always come with their offset, also around the
  switch to and from daylight saving time.

It covers trains from station to station only: no addresses, no trams or metro, no fares.

## Example questions

| You ask | A matching call |
|---|---|
| "When is the next train from Leuven?" | `next_trains(station="Leuven")` |
| "Welke treinen komen om 18 uur aan in Gent-Sint-Pieters?" | `next_trains(station="Gent-Sint-Pieters", direction="arrivals", at="2026-12-28T18:00")` |
| "I need to be in Leuven by 9 on Monday, coming from Gent-Sint-Pieters." | `plan_trip(origin="Gent-Sint-Pieters", destination="Leuven", arrive_by="2026-12-28T09:00")` |
| "Where is the IC 2607 now, and when does it reach Leuven?" | `follow_train(train="IC 2607")` |
| "Y a-t-il des travaux autour de Charleroi ?" | `disruptions(kind="planned", station="Charleroi", language="fr")` |
| "Which stations does Antwerp have?" | `find_station(query="Antwerp", limit=20)` |

These show how the tools are meant to be used. Whether Claude picks them this way hasn't been
measured yet.

## Quick start

You need [uv](https://docs.astral.sh/uv/). uvx downloads the server and runs it, with no clone
and no virtual environment to manage, and installs Python 3.13 if necessary:

```powershell
uvx --from git+https://github.com/OrfeoTerkuci/trains-mcp trains-mcp check
```

`check` sends a few live requests to iRail and prints one line per kind of data. The exit code is 1
if one of them fails.

Without a command, the server talks MCP over stdin and stdout, so on its own it just waits for a
client. Register it with your MCP client as shown below.

## Using it from an MCP client

### Claude Desktop

1. Open `claude_desktop_config.json` through **Settings → Developer → Edit Config**. On Windows it
   is `%APPDATA%\Claude\claude_desktop_config.json`. The Microsoft Store version keeps it under
   `%LOCALAPPDATA%\Packages\Claude_<id>\LocalCache\Roaming\Claude\`.
2. Add `trains` under `mcpServers`, next to any servers that are already there. For example:

   ```json
   {
     "mcpServers": {
       "trains": {
         "command": "uvx",
         "args": ["--from", "git+https://github.com/OrfeoTerkuci/trains-mcp", "trains-mcp"]
       }
     }
   }
   ```

3. Quit Claude Desktop completely and start it again. Closing the window isn't enough, because it
   keeps running in the system tray. Quitting also stops any sessions that are still running in it.

If the server doesn't show up, Claude Desktop may not find `uvx` on its `PATH`. In that case, use
the full path as `command`; `where.exe uvx` prints it. The server's log is under
**Settings → Developer**.

### Claude Code

```powershell
claude mcp add trains -- uvx --from git+https://github.com/OrfeoTerkuci/trains-mcp trains-mcp
```

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `find_station` | `query`, `limit` (1–50, default 5) | Matching stations, best first: id, names in Dutch, French and English, coordinates, and whether the match is exact. |
| `next_trains` | `station`, `direction` (`departures` or `arrivals`), `at`, `limit` (1–50, default 10), `language` | The next trains: destination or origin, scheduled and expected time, delay, cancellation, platform and platform change, and expected crowding if known. |
| `plan_trip` | `origin`, `destination`, `depart_at` or `arrive_by`, `limit` (1–10, default 5), `language` | Trips with their duration, number of changes, alerts, and every leg: train, times, platforms, delay, and the time left to change. |
| `follow_train` | `train`, `date`, `language` | One train: whether it's running, the last stop it reached, the next one, and all its stops with scheduled and expected times, delay, cancellation, platform and platform change. |
| `disruptions` | `kind` (`all`, `disturbance` or `planned`), `station`, `language` | Current problems and planned works, with links. |

- **Stations** are a name or an id from `find_station`.
- **Times** need a date and a time, such as `2026-12-28T09:00`. Without an offset, that is Belgian
  time. Without a time, the tools start from now.
- **Trains** are a type and number as the other tools return them, such as `IC 2607`, or just the
  number. iRail ignores the type, so `L 2607` gives the same train.
- **`date`** is today or later, such as `2026-12-28`.
- **`language`** is `en` (default), `nl`, `fr` or `de`, for the station names and messages in the
  result.

All tools are read-only and return structured output.

### Limits

- Without a time, `next_trains` covers the next hour. With a time, iRail returns about 50 trains
  from then on.
- iRail fails for dates too far from today, because it doesn't have that timetable. It doesn't say
  where the limit is.
- `follow_train` knows the last stop and the next one, not where the train is in between.
- `follow_train` is only live for today. For a later day it returns the timetable, without
  platforms, delays or cancellations, and `live` is false. After midnight, a train that left the
  evening before probably can't be followed live, because iRail counts it as the previous day's.
- iRail can't follow every train that `next_trains` lists. Some international trains, such as
  certain ICE and Eurostar trains, aren't found. For a few others, such as the S9 trains on
  24 December 2026, iRail returns a server error each time.
- SNCB/NMBS abbreviates station names in its messages, as in "Brux.-Midi/Brus.-Zuid". The `station`
  filter of `disruptions` can therefore miss some.
- In the hour that occurs twice when daylight saving time ends, you can't choose which of the two
  you mean, because iRail only takes the time on the clock.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `IRAIL_RATE_PER_SEC` | `2` | Requests per second to iRail, at most 3. |
| `TRAINS_MCP_LIVE_TTL` | `30` | Seconds to cache departures, arrivals, trips and followed trains. |
| `TRAINS_MCP_DISRUPTIONS_TTL` | `300` | Seconds to cache disruptions. |
| `TRAINS_MCP_STATIONS_TTL` | `86400` | Seconds to cache the station list. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |

The server checks these at startup. An invalid value stops it with a message naming the variable.

## Design notes

[Design notes](docs/design-notes.md) covers station matching, times, validation, retries, rate
limiting, caching, errors and logging.

## Development

In a clone of this repository:

```powershell
uv sync
uv run pytest
uv run ruff check
uv run ruff format --check
uv run ty check --error-on-warning
```

To try your own copy in an MCP client, use `uv` as `command`, with
`["--directory", "C:\\path\\to\\trains-mcp", "run", "trains-mcp"]` as `args`.

The tests never call the network. respx mocks every HTTP request, and any request without a mock
fails the test. The fixtures in `tests/fixtures/` are real iRail responses from 24 December 2026,
trimmed but with their values unchanged. They have no fully cancelled train and no trip with a
walking part, so the tests for those cases change a recorded response. To record the fixtures again:

```powershell
uv run python scripts/record_fixtures.py
```

CI (GitHub Actions) is set up to run the same checks on Ubuntu and Windows with Python 3.13, and on
Ubuntu with Python 3.14.

## Roadmap

These are not in the first version:
- A door-to-door commute tool: from an address to the nearest station, with walking or bus time.
- The composition of a train: carriages, toilets, space for bikes.
- An eval that measures whether Claude uses the tools well.
- Publishing to PyPI, so a plain `uvx trains-mcp` works.

## Contributing

Maintained in my spare time; issues and PRs welcome, responses best-effort.
See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and checks, and [SECURITY.md](SECURITY.md) to
report a vulnerability.

## Licence and data

The code is under the MIT licence. See [LICENSE](LICENSE).

The data comes from the [iRail API](https://docs.irail.be), run by volunteers, and originates from
SNCB/NMBS. The [iRail station list](https://github.com/iRail/stations) is in the public domain
(CC0). This project is not affiliated with iRail or SNCB/NMBS. iRail allows 3 requests per second
per IP address; please keep to that if you change the code.
