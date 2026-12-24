"""Finding a station by name: in three languages, with typos, without guessing."""

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher

from trains_mcp.config import STATION_ID
from trains_mcp.errors import InvalidInputError, NotFoundError
from trains_mcp.models import Station

# How well a name matches, best first. A typo scores its similarity, so below 1.
EXACT = 4.0
ALL_WORDS = 3.0
WORD_STARTS = 2.0

MIN_SIMILARITY = 0.75
CLEAR_LEAD = 0.05
MAX_OPTIONS = 12

_SAINT = re.compile(r"\b(sint|saint|sainte|sankt|ste)\b")


@dataclass(frozen=True, slots=True)
class Match:
    station: Station
    score: float


def normalise(name: str) -> str:
    """Lowercase words without accents or punctuation, and one spelling of "saint"."""
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _SAINT.sub("st", " ".join(re.findall(r"[a-z0-9]+", plain)))


class StationIndex:
    def __init__(self, stations: Iterable[Station]) -> None:
        self._by_id = {s.id: s for s in stations}
        self._names = {s.id: _searchable_names(s) for s in self._by_id.values()}

    def __len__(self) -> int:
        return len(self._by_id)

    def search(self, query: str) -> list[Match]:
        """All stations that match, best first. Typos only count if nothing else matches."""
        if STATION_ID.fullmatch(query.strip()):
            station = self._by_id.get(query.strip())
            return [Match(station, EXACT)] if station else []
        wanted = normalise(query)
        if not wanted:
            return []
        matches = self._score(wanted, _word_score) or self._score(wanted, _similarity)
        return sorted(matches, key=lambda m: (-m.score, m.station.name))

    def resolve(self, query: str) -> Station:
        """The one station that is meant. Raises if there is none, or if it isn't clear which."""
        matches = self.search(query)
        if not matches:
            raise NotFoundError(
                f"No station matches {query!r}. Only railway stations work, not streets "
                "or towns without a station."
            )
        best = matches[0]
        if best.score == EXACT:
            rivals = [m for m in matches if m.score == EXACT]
        elif best.score > 1:
            # Part of a name must fit one station only, even if another fits it less well.
            rivals = matches
        else:
            rivals = [m for m in matches if m.score >= best.score - CLEAR_LEAD]
        if len(rivals) == 1:
            return best.station
        options = "; ".join(f"{m.station.name} ({m.station.id})" for m in matches[:MAX_OPTIONS])
        more = f"; and {len(matches) - MAX_OPTIONS} more" if len(matches) > MAX_OPTIONS else ""
        raise InvalidInputError(
            f"{query!r} can be more than one station: {options}{more}. "
            "Call again with the full name or id of one of them."
        )

    def names(self, station: Station) -> frozenset[str]:
        """The station's normalised names in every language."""
        return self._names[station.id]

    def _score(self, wanted: str, score: Callable[[str, str], float]) -> list[Match]:
        scored = (
            Match(station, max(score(wanted, name) for name in self._names[station.id]))
            for station in self._by_id.values()
        )
        return [m for m in scored if m.score > 0]


def _word_score(wanted: str, name: str) -> float:
    if wanted == name:
        return EXACT
    words = name.split()
    if all(w in words for w in wanted.split()):
        return ALL_WORDS
    if all(any(word.startswith(w) for word in words) for w in wanted.split()):
        return WORD_STARTS
    return 0


def _similarity(wanted: str, name: str) -> float:
    matcher = SequenceMatcher(None, wanted, name)
    # The quick checks are upper bounds, and skip the slow comparison for most names.
    if matcher.real_quick_ratio() < MIN_SIMILARITY or matcher.quick_ratio() < MIN_SIMILARITY:
        return 0
    ratio = matcher.ratio()
    return ratio if ratio >= MIN_SIMILARITY else 0


def _searchable_names(station: Station) -> frozenset[str]:
    names = station.names
    full = (station.name, names.nl, names.fr, names.en)
    # Bilingual names come as "Brussel-Zuid/Bruxelles-Midi": each half is a name of its own.
    return frozenset(normalise(part) for name in full for part in (name, *name.split("/"))) - {""}
