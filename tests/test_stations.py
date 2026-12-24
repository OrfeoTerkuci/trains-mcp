import pytest

from tests.conftest import read_fixture
from trains_mcp.errors import InvalidInputError, NotFoundError
from trains_mcp.models import Station, StationNames
from trains_mcp.stations import StationIndex, normalise


@pytest.fixture(scope="module")
def index() -> StationIndex:
    """The full station list of 24 December 2026."""
    nl, fr, en = (
        {s["id"]: s for s in read_fixture(f"stations_{lang}")["station"]}
        for lang in ("nl", "fr", "en")
    )
    return StationIndex(
        Station(
            id=i,
            name=s["standardname"],
            names=StationNames(nl=nl[i]["name"], fr=fr[i]["name"], en=s["name"]),
            latitude=float(s["locationY"]),
            longitude=float(s["locationX"]),
        )
        for i, s in en.items()
    )


def test_normalise() -> None:
    assert normalise("Liège-Saint-Lambert") == "liege st lambert"
    assert normalise("Gent-Sint-Pieters") == normalise("GENT st. pieters")


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("Leuven", "Leuven"),
        ("Louvain", "Leuven"),
        ("BE.NMBS.008833001", "Leuven"),
        ("Bergen", "Mons"),
        ("Hal", "Halle"),
        ("Bruges", "Brugge"),
        ("Bruxelles-Midi", "Brussel-Zuid/Bruxelles-Midi"),
        ("brussel zuid", "Brussel-Zuid/Bruxelles-Midi"),
        ("Brussels Midi", "Brussel-Zuid/Bruxelles-Midi"),
        ("Gand Saint-Pierre", "Gent-Sint-Pieters"),
        ("Gent St-Pieters", "Gent-Sint-Pieters"),
        ("Ghent Sint-Pieters", "Gent-Sint-Pieters"),
        ("liege guillemins", "Liège-Guillemins"),
        ("Brussels Airport", "Brussels Airport - Zaventem"),
        # Typos
        ("Leuvn", "Leuven"),
        ("Mechlen", "Mechelen"),
        ("Gent-Sint-Pietrs", "Gent-Sint-Pieters"),
        ("Brussel-Zuit", "Brussel-Zuid/Bruxelles-Midi"),
    ],
)
def test_resolves_a_name(index: StationIndex, query: str, name: str) -> None:
    assert index.resolve(query).name == name


@pytest.mark.parametrize(
    ("query", "options"),
    [
        ("Gent", ["Gent-Dampoort (BE.NMBS.008893120)", "Gent-Sint-Pieters (BE.NMBS.008892007)"]),
        ("Luik", ["Liège-Guillemins", "Liège-Saint-Lambert"]),
        ("Berchem", ["Antwerpen-Berchem", "Sint-Agatha-Berchem"]),
        ("Brussels", ["Brussel-Centraal", "Brussel-Zuid", "Brussel-Noord"]),
    ],
)
def test_does_not_guess(index: StationIndex, query: str, options: list[str]) -> None:
    with pytest.raises(InvalidInputError, match="more than one station") as info:
        index.resolve(query)
    assert all(option in str(info.value) for option in options)


def test_a_long_list_of_options_is_cut(index: StationIndex) -> None:
    with pytest.raises(InvalidInputError, match=r"; and \d+ more\. Call again"):
        index.resolve("Sint")


@pytest.mark.parametrize("query", ["Retie", "BE.NMBS.009999999", "...", "Xyzzy"])
def test_no_match(index: StationIndex, query: str) -> None:
    with pytest.raises(NotFoundError, match="No station matches"):
        index.resolve(query)


def test_search_puts_the_best_match_first(index: StationIndex) -> None:
    names = [m.station.name for m in index.search("Brugge")]
    assert names[0] == "Brugge"
    assert len(names) > 1
