from pydantic import BaseModel


class WikiSection(BaseModel):
    """One section of a Wikivoyage city page (CC BY-SA), with a link back to it."""

    title: str  # the section's own heading, e.g. "Palaces"
    path: str  # heading path, e.g. "See > Palaces"
    url: str  # page URL with the section anchor
    text: str
