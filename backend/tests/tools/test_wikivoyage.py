import httpx
import pytest

from app.models.wiki import WikiSection
from app.tools import NotFoundError
from app.tools.wikivoyage import rank_sections, split_sections, wikivoyage_sections

EXTRACT = (
    "Intro about the pink city.\n\n\n== See ==\n\n=== Palaces ===\nThe City Palace and Amber "
    "palace are royal palaces.\n\n=== Markets ===\nBapu Bazaar sells textiles.\n\n"
    "== Get around ==\nAutorickshaws and buses.\n"
)


def sections() -> list[WikiSection]:
    return split_sections("Jaipur", EXTRACT)


def test_split_builds_paths_and_anchored_links():
    by_title = {s.title: s for s in sections()}

    # "See" has no text of its own (only subsections), so it yields no section.
    assert list(by_title) == ["Overview", "Palaces", "Markets", "Get around"]
    assert by_title["Palaces"].path == "See > Palaces"
    assert by_title["Palaces"].url == "https://en.wikivoyage.org/wiki/Jaipur#Palaces"
    assert by_title["Get around"].url.endswith("#Get_around")
    assert by_title["Overview"].url == "https://en.wikivoyage.org/wiki/Jaipur"


def test_ranking_prefers_the_matching_section_and_drops_non_matches():
    ranked = rank_sections(sections(), "palace history")

    assert ranked[0].title == "Palaces"
    assert all("palace" in (s.text + s.path).lower() for s in ranked)
    assert "Markets" not in [s.title for s in ranked]


def test_ranking_with_no_usable_terms_returns_nothing():
    assert rank_sections(sections(), "the and of") == []
    assert rank_sections([], "palace") == []


def test_ranking_respects_k_and_is_deterministic():
    secs = sections()
    assert len(rank_sections(secs, "palace bazaar autorickshaws", k=2)) == 2
    assert rank_sections(secs, "palace bazaar") == rank_sections(secs, "palace bazaar")


def test_fetch_from_recorded_page(run_async, make_client, load_fixture, settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.url.params)
        return httpx.Response(200, json=load_fixture("wikivoyage_jaipur.1.json"))

    async def go():
        async with make_client(handler) as client:
            return await wikivoyage_sections("Jaipur", client=client, settings=settings)

    result = run_async(go())

    assert seen["titles"] == "Jaipur" and seen["explaintext"] == "1"
    titles = {s.title for s in result}
    assert {"Overview", "Amber Fort", "By train"} <= titles
    assert all(s.url.startswith("https://en.wikivoyage.org/wiki/Jaipur") for s in result)
    assert rank_sections(result, "fort palace")  # the recorded page can answer a query


def test_missing_page_raises_not_found(run_async, make_client, settings):
    body = {"query": {"pages": {"-1": {"title": "Nowhereville", "missing": ""}}}}

    async def go():
        async with make_client(lambda r: httpx.Response(200, json=body)) as client:
            return await wikivoyage_sections("Nowhereville", client=client, settings=settings)

    with pytest.raises(NotFoundError):
        run_async(go())
