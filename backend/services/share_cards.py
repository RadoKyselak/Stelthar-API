"""The six pictures a link to the site itself can show, and which one it shows.

An app reads the picture when it draws the preview and never says which one a
person saw. So a link made with "Share Mirador" names its picture in the
address (/?card=hello): that link always shows that picture, and a tap on it
can be counted for it (utils/usage.py). A link without one gets any
of the six, picked afresh each time the page is fetched. An app that keeps a
link's preview keeps the picture it first got; a named link gets past that.
"""
import random
import re
from html import escape
from typing import Optional

from utils.usage import CARDS

# What the picture shows, for someone who cannot see it.
ALT = {
    "capitol": "The U.S. Capitol with fireworks and confetti",
    "whitehouse": "The White House with fireworks and confetti",
    "lincoln": "The Lincoln Memorial with fireworks and confetti",
    "hello": "A red telephone whose cord spells hello",
    "camera": "An instant camera shooting out photos of U.S. landmarks",
    "gumball": "A gumball machine bursting open",
}
FILES = {card: f"share-{card}.jpg" for card in CARDS}


def any_card() -> str:
    return random.choice(CARDS)


def set_meta(html: str, attr: str, name: str, content: str) -> str:
    """Replace the content of <meta {attr}="{name}" content="...">. Raises if
    the tag is gone, so an edit to index.html cannot silently break previews."""
    pattern = re.compile(rf'(<meta {attr}="{re.escape(name)}" content=")[^"]*(")')
    if not pattern.search(html):
        raise LookupError(f"index.html has no <meta {attr}=\"{name}\">")
    return pattern.sub(lambda m: m.group(1) + escape(content, quote=True) + m.group(2), html, count=1)


def set_picture(html: str, address: str, kind: str, alt: str) -> str:
    for attr, name, content in (("property", "og:image", address), ("property", "og:image:type", kind),
                                ("property", "og:image:alt", alt), ("name", "twitter:image", address)):
        html = set_meta(html, attr, name, content)
    return html


def with_card(html: str, card: Optional[str] = None) -> str:
    """The page with this card as its preview picture (default: any of the six)."""
    import config
    named = card in CARDS
    card = card if named else any_card()
    html = set_picture(html, f"{config.PUBLIC_BASE_URL}/static/{FILES[card]}", "image/jpeg", ALT[card])
    if named:
        # An app that merges links by og:url would otherwise show another card.
        html = set_meta(html, "property", "og:url", f"{config.PUBLIC_BASE_URL}/?card={card}")
    return html
