# Design notes

How the server is built, and why. Paths are relative to `src/trains_mcp/`.

**Layers.** `server.py` holds the tools. They turn arguments into a station and a time, and ask
`irail.py`, which knows the API. `stations.py` and `times.py` don't know about HTTP or MCP, so a
later tool, such as a door-to-door commute planner, can use the same parts.

**Finding a station.** `StationIndex` (`stations.py`) searches the full station list locally, which
is cached for a day. iRail can match names itself, but doesn't say when a name is ambiguous.
- It compares names without accents, punctuation or capitals, in Dutch, French and English, and
  treats "Sint", "Saint" and "St" as the same word.
- An exact name wins: "Halle" is Halle, whatever else starts that way. Part of a name only works
  if it fits one station.
- Typos are only considered if nothing else matches, and only accepted if one station is clearly
  the closest.
- Otherwise the error lists the options with their ids, so the model can ask or choose. Guessing
  "Gent-Sint-Pieters" for "Gent" would be right most of the time, and wrong without anyone noticing.

Every result names the station that was used.

**Times.** iRail takes the time on a Belgian clock and returns Unix timestamps.
- An argument without an offset is Belgian time; one with an offset is converted.
- A date without a time is rejected. It would silently become midnight.
- A time that the switch to daylight saving time skips is rejected.
- Results carry their offset, so the hour that occurs twice in October is clear in the output. In
  the input it isn't: iRail has no way to say which of the two is meant.

**Arriving on time.** For `arrive_by`, the server returns the last trips that iRail finds, not the
first, because someone who has to be there by 9:00 rarely wants the 7:55 arrival. iRail's own
`results` parameter keeps the first ones, so the server doesn't use it.

**Changes.** `transfer_minutes` is computed from the expected times, not the timetable. A delay that
breaks a connection shows up as a negative number.

**Following a train.** iRail finds a train by its number and ignores the type: "L 3638" returns
IC 3638. The server therefore sends the number only, and the result has the train's real name. A
name written together, such as "S53687", goes to iRail as it is, because the line and the number
can't be told apart without knowing the lines.

iRail marks the stops that a train has reached, but those marks can't be used as they are:
- Cancelled stops are marked too, so a train that starts halfway seems to have passed them all. The
  server leaves cancelled stops out of the progress.
- Hours after a train has arrived, the marks are gone, as if it still has to leave. If no stop is
  marked and the expected arrival at the last stop has passed, the train has arrived.
- A train with fewer than two stops left that aren't cancelled counts as cancelled.

The result names the last stop reached and the next one. Anything more precise would be a guess.

Only today is live. For other days iRail returns the timetable, with every delay at 0, so the result
says `live: false` and has no progress. Past days are refused: a delay of 0 would look like a fact.

For a few trains iRail returns a 500 every time, which looks the same as an outage. The error
therefore also points to `next_trains`, which does show the train.

**Validation at the boundary.** iRail sends every number and flag as a string. Lenient Pydantic wire
models parse them and ignore unknown fields, so additions don't break anything. They are converted
to strict output models: frozen, no extra fields, times with an offset, real URLs. A response that
is missing a field becomes an "unexpected shape" error rather than a `KeyError`.

**Retries.** `UpstreamClient` (`upstream/client.py`) retries 429, 500, 502, 503 and 504 responses,
connection errors and timeouts: up to three attempts with exponential backoff and full jitter. It
follows a `Retry-After` header, unless that asks for longer than 8 seconds; then it reports the wait
instead of holding the tool call open. Other 4xx responses are not retried.

iRail also answers 504 for a date outside its timetable. The server can't tell that from an outage,
so for dates more than 60 days away the error names the date as a possible cause.

**Rate limiting.** iRail allows 3 requests per second per IP address, plus a burst of 5. The server
spaces its requests half a second apart and never uses the burst, since other programs may share
the address. Callers queue rather than fail, and retries go through the same limiter.

**Caching.** `LoadingCache` (`upstream/cache.py`) gets TTL expiry and LRU eviction from
`cachetools`, and adds single flight: concurrent requests for the same missing key share one
upstream call. iRail sends no cache lifetime, so these are choices:
- 30 seconds for live data: enough for follow-up questions, short enough for a changing delay.
- 5 minutes for disruptions, a day for stations.
- Failed loads are not cached. `as_of` in every live result says when iRail produced the data.

**Errors.** Expected failures raise a `TrainsError` subclass. The server turns these into MCP tool
errors with a message that says what to do next. Anything else is a bug and stays visible as one.

**Logging.** One JSON object per line, on stderr, because stdout carries the MCP protocol. The logs
hold the path and status of a request, but not its query string: that says where and when someone
travels. For the same reason, a failed tool call is logged with the type of the error, not its text,
and the MCP SDK's own log line with that text is turned off.

**User-Agent.** iRail asks callers to identify themselves. The server sends its name and version.
