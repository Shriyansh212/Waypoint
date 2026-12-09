"""Wikivoyage: fetch a city page, split it into sections, rank them for a query.

This is the retrieval half of the research node's RAG. It is deliberately lexical (BM25-style
term scoring over the sections of one page) rather than vector search: one city page has a
few dozen sections, so embeddings would add a dependency and a second API for no gain.
"""

import math
import re
from collections import Counter
from urllib.parse import quote

import httpx

from app.config import Settings
from app.models.wiki import WikiSection
from app.tools._http import NotFoundError, client_scope, request_json, resolve_settings

API_URL = "https://en.wikivoyage.org/w/api.php"
PAGE_URL = "https://en.wikivoyage.org/wiki/"
MAX_SECTION_CHARS = 1500  # what one section may contribute to a prompt

_HEADING = re.compile(r"^(={2,4})\s*(.+?)\s*\1\s*$", re.MULTILINE)
_WORD = re.compile(r"[a-z][a-z'-]{2,}")
_STOPWORDS = frozenset(
    "the and for with that this are was were from have has not but you your can will its "
    "their there also into more than they when what which who how all any may one two".split()
)


async def wikivoyage_sections(
    city: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> list[WikiSection]:
    """Sections of the English Wikivoyage page for `city`. Raises NotFoundError if absent."""
    settings = resolve_settings(settings)
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            API_URL,
            label="wikivoyage page",
            params={
                "action": "query",
                "prop": "extracts",
                "explaintext": 1,
                "exsectionformat": "wiki",
                "redirects": 1,
                "format": "json",
                "titles": city,
            },
        )
    pages = (data.get("query") or {}).get("pages") or {}
    page = next(iter(pages.values()), None)
    if not page or "missing" in page or not page.get("extract"):
        raise NotFoundError(f"no Wikivoyage page for {city!r}")
    return split_sections(page["title"], page["extract"])


def split_sections(page_title: str, extract: str) -> list[WikiSection]:
    """Split MediaWiki plain text ("== Heading ==" markers) into sections."""
    matches = list(_HEADING.finditer(extract))
    chunks: list[tuple[list[str], str]] = [
        ([], extract[: matches[0].start()] if matches else extract)
    ]
    parents: dict[int, str] = {}
    for i, match in enumerate(matches):
        level, heading = len(match.group(1)), match.group(2)
        parents = {lvl: h for lvl, h in parents.items() if lvl < level}
        parents[level] = heading
        path = [parents[lvl] for lvl in sorted(parents)]
        end = matches[i + 1].start() if i + 1 < len(matches) else len(extract)
        chunks.append((path, extract[match.end() : end]))

    base = PAGE_URL + quote(page_title.replace(" ", "_"))
    sections = []
    for path, body in chunks:
        text = body.strip()
        if not text:
            continue
        if not path:
            sections.append(WikiSection(title="Overview", path="Overview", url=base, text=text))
            continue
        anchor = quote(path[-1].replace(" ", "_"))
        sections.append(
            WikiSection(
                title=path[-1],
                path=" > ".join(path),
                url=f"{base}#{anchor}",
                text=text,
            )
        )
    return sections


def _terms(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOPWORDS]


def rank_sections(sections: list[WikiSection], query: str, k: int = 6) -> list[WikiSection]:
    """The `k` sections that best match `query`, best first; ties keep page order.

    BM25 with the usual k1=1.5, b=0.75. A term in the heading counts triple, because a
    section titled "Palaces" is a better answer to "palace" than one that mentions it once.
    Sections with no matching term are never returned.
    """
    query_terms = set(_terms(query))
    if not query_terms or not sections:
        return []
    docs = [Counter(_terms(s.text)) + Counter(_terms(s.path) * 3) for s in sections]
    lengths = [sum(d.values()) or 1 for d in docs]
    avg_len = sum(lengths) / len(lengths)
    n = len(sections)

    scores = []
    for doc, length in zip(docs, lengths, strict=True):
        score = 0.0
        for term in query_terms:
            tf = doc.get(term, 0)
            if not tf:
                continue
            df = sum(1 for d in docs if term in d)
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * length / avg_len))
        scores.append(score)

    order = sorted(range(n), key=lambda i: (-scores[i], i))
    return [sections[i] for i in order if scores[i] > 0][:k]
