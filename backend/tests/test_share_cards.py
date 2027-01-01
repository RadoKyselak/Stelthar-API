"""Shared links: the claim's own picture, the six pictures of the site, and the
count of taps (config.SHARE_CARDS).

The point of the question is that nothing a person sees before tapping gives the
answer, and the point of the count is that an app drawing a preview is not a
person. Those two are what most of this file holds in place.
"""
import json
import re
import struct
import zlib
from unittest.mock import patch

import pytest

import config
from claims.verdict import (CONTRADICTED, HIGH, LOW, MISLEADING, MOSTLY_ACCURATE, NO_SERIES, NO_VERDICT, SUPPORTED)
from routes import share
from services import claim_card, share_cards
from services.verify_v2 import VerificationV2
from utils import spend_guard, usage

CLAIM = "The U.S. added 200,000 jobs in November 2026"
SAFARI = {"accept": "text/html", "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0) AppleWebKit/605 Safari/604"}
# What Messages sends when it draws a preview: it says Mozilla, and is not a person.
MESSAGES = {"accept": "text/html", "user-agent": "Mozilla/5.0 (Macintosh) AppleWebKit/601 Safari/601 "
                                                 "facebookexternalhit/1.1 Facebot Twitterbot/1.0"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(config, "SHARE_CARDS", True)
    spend_guard._reset_for_tests()
    spend_guard._store = spend_guard._MemoryStore()
    yield
    spend_guard._reset_for_tests()


def opened(test_client, verdict=CONTRADICTED, claim=CLAIM, headers=SAFARI, **extra):
    async def fake(claim, allow_grounding=True, client_ip=None):
        settled = verdict != NO_VERDICT
        return VerificationV2(claim=claim, verdict=verdict, headline="BLS reports a loss of 6,000.", tier="structured",
                              confidence=HIGH if settled else LOW, reason=None if settled else NO_SERIES, **extra)
    with patch.object(share, "verify", fake):
        return test_client.get("/c", params={"claim": claim}, headers=headers, follow_redirects=False)


def meta(html, name):
    return re.search(rf'<meta (?:property|name)="{name}" content="([^"]*)"', html).group(1)


def size_of(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", png[16:24])


async def totals():
    return (await usage.report(days=1))["totals"]


class TestTheAnswerIsNotGivenAway:
    @pytest.mark.parametrize("verdict", [SUPPORTED, MOSTLY_ACCURATE, CONTRADICTED, MISLEADING])
    def test_nothing_in_the_preview_says_it(self, test_client, verdict):
        r = opened(test_client, verdict)
        head = r.text.split("</head>")[0]
        assert verdict.lower() not in head.lower() and "6,000" not in head
        assert meta(head, "og:title") == f"True or false? “{CLAIM}”" == meta(head, "twitter:title")
        assert "/c.png?claim=The%20U.S.%20added" in meta(head, "og:image") and meta(head, "og:image") == meta(head, "twitter:image")
        assert meta(head, "og:image:type") == "image/png"

    def test_the_words_copied_with_the_link_do_not_say_it(self, test_client):
        block = re.search(r'id="shared">(.*?)</script>', opened(test_client).text, re.S).group(1)
        assert json.loads(block)["display"]["share_text"] == f"True or false? “{CLAIM}”"

    def test_a_verdict_from_the_paid_search_is_shared_with_its_verdict(self):
        """Its page runs on free data only, so it has no question to ask."""
        from services.verify_v2 import to_response_dict
        v = VerificationV2(claim=CLAIM, verdict=SUPPORTED, headline="h", tier="grounded", confidence=HIGH)
        assert to_response_dict(v)["display"]["share_text"].startswith("Supported")

    def test_the_page_itself_opens_on_the_answer(self, test_client):
        r = opened(test_client)
        assert 'id="shared"' in r.text and "<body>" in r.text and "6,000" in r.text

    def test_a_claim_the_check_cannot_settle_is_never_asked(self, test_client):
        r = opened(test_client, NO_VERDICT, "The moon is made of cheese")
        assert "c.png" not in r.text
        assert "True or false" not in r.text
        assert "/static/share-" in meta(r.text, "og:image")

    def test_text_from_the_address_is_never_markup(self, test_client):
        r = opened(test_client, claim='Jobs rose 3.6% "><img src=x onerror=alert(1)> </h1><script>alert(2)</script>')
        assert "<img src=x" not in r.text and "<script>alert" not in r.text

    def test_off_returns_to_the_verdict(self, test_client, monkeypatch):
        monkeypatch.setattr(config, "SHARE_CARDS", False)
        r = opened(test_client)
        assert "og-contradicted.png" in r.text and "c.png" not in r.text
        assert meta(r.text, "og:title").startswith("Contradicted")


class TestTheClaimsPicture:
    def test_it_is_a_picture_of_the_size_previews_expect(self, test_client):
        r = test_client.get("/c.png", params={"claim": CLAIM})
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and size_of(r.content) == (1200, 630)
        assert len(r.content) < 100_000 and "max-age" in r.headers["cache-control"]

    def test_every_row_of_it_is_whole(self):
        png = claim_card.draw(CLAIM)
        at, data = 8, b""
        while at < len(png):
            n, kind = struct.unpack(">I4s", png[at:at + 8])
            body = png[at + 8:at + 8 + n]
            assert zlib.crc32(kind + body) == struct.unpack(">I", png[at + 8 + n:at + 12 + n])[0]
            data += body if kind == b"IDAT" else b""
            at += 12 + n
        assert len(zlib.decompress(data)) == 630 * 1201

    def test_two_claims_have_two_pictures(self):
        assert claim_card.draw(CLAIM) != claim_card.draw(CLAIM.replace("200,000", "300,000"))

    def test_a_long_claim_is_smaller_and_still_whole(self):
        long = "Inflation hit 9.1% in June 2022, and it has since come down to less than 4%, while unemployment stayed under 5%"
        size, lines = claim_card._layout(long)
        assert size < claim_card._layout("GDP grew 2.9% in 2023")[0]
        assert " ".join(lines) == f"“{long}”"

    @pytest.mark.parametrize("claim", ["word " * 110, "x" * 200, "日本の GDP は 2.9% 伸びた"])
    def test_one_it_cannot_show_whole_gets_another_picture_not_a_cut_one(self, test_client, claim):
        assert claim_card.draw(claim) is None
        r = test_client.get("/c.png", params={"claim": claim}, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].startswith("/static/share-")

    def test_a_letter_the_font_lacks_is_spelled_without_its_mark(self):
        assert "Dusan" in " ".join(claim_card._layout("Dušan earned $3 million in 2023")[1])

    def test_it_runs_no_check(self, test_client):
        async def never(*a, **k):
            raise AssertionError("a picture must not run a check")
        with patch.object(share, "verify", never):
            assert test_client.get("/c.png", params={"claim": CLAIM}).status_code == 200

    def test_it_has_its_own_allowance(self, test_client, monkeypatch):
        monkeypatch.setattr(config, "PICTURE_PER_MINUTE", 1)
        codes = [test_client.get("/c.png", params={"claim": CLAIM}).status_code for _ in range(2)]
        assert codes == [200, 429] and opened(test_client).status_code == 200


class TestTheSitesPictures:
    def test_a_plain_link_gets_any_of_them_afresh_each_time(self, test_client):
        """Not one a day: two shares in a row should be able to differ."""
        seen = {meta(test_client.get("/", headers=MESSAGES).text, "og:image") for _ in range(120)}
        assert seen == {f"https://getmirador.tech/static/share-{card}.jpg" for card in usage.CARDS}

    @pytest.mark.parametrize("card", usage.CARDS)
    def test_a_link_can_name_its_picture(self, test_client, card):
        r = test_client.get("/", params={"card": card}, headers=MESSAGES)
        assert meta(r.text, "og:image") == f"https://getmirador.tech/static/share-{card}.jpg" == meta(r.text, "twitter:image")
        assert meta(r.text, "og:url") == f"https://getmirador.tech/?card={card}"
        assert meta(r.text, "og:image:type") == "image/jpeg" and meta(r.text, "og:image:alt") == share_cards.ALT[card]
        assert '<link rel="canonical" href="https://getmirador.tech/">' in r.text
        picture = test_client.get(f"/static/share-{card}.jpg")
        assert picture.status_code == 200 and picture.headers["content-type"] == "image/jpeg"
        assert picture.content[:2] == b"\xff\xd8" and len(picture.content) < 600_000

    def test_a_name_that_is_not_a_card_is_ignored(self, test_client):
        r = test_client.get("/", params={"card": '"><script>x'}, headers=SAFARI)
        assert "<script>x" not in r.text and meta(r.text, "og:url") == "https://getmirador.tech/"
        assert meta(r.text, "og:image").split("/static/")[1] in share_cards.FILES.values()

    def test_the_share_button_offers_every_card(self):
        script = (share._INDEX.parent / "app.js").read_text(encoding="utf-8")
        assert json.loads(re.search(r"const cards = (\[[^\]]*\])", script).group(1)) == list(usage.CARDS)


class TestTaps:
    async def test_a_person_opening_a_link_is_counted_by_its_picture(self, test_client):
        test_client.get("/", params={"card": "hello"}, headers=SAFARI)
        opened(test_client)
        got = await totals()
        assert got["tap:hello"] == 1 and got["tap:claim"] == 1

    async def test_an_app_drawing_the_preview_is_not(self, test_client):
        test_client.get("/", params={"card": "hello"}, headers=MESSAGES)
        opened(test_client, headers=MESSAGES)
        assert not [k for k in await totals() if k.startswith("tap:")]

    async def test_a_plain_visit_or_a_made_up_card_is_not(self, test_client):
        test_client.get("/", headers=SAFARI)
        test_client.get("/", params={"card": "nope"}, headers=SAFARI)
        assert not [k for k in await totals() if k.startswith("tap:")]
