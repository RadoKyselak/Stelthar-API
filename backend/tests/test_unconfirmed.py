"""An answer that says it could not confirm what it rests on gives no verdict.

Live on 2026-12-21: "It costs nearly 4¢ to make a single cent" came back
Misleading, high confidence, on a figure "per a secondary summary ... which I
could not confirm on an official page".
"""
import pytest

from evidence.grounded import UNCONFIRMED, _parse_fields

PENNY = ("The claim's present tense is misleading because the Mint's FY2025 figure is 3.02 cents, per a "
         "secondary summary of the Mint's FY2025 report, which I could not confirm on an official page.")


def fields(why, verdict="MISLEADING"):
    return _parse_fields(f"VERDICT: {verdict}\nOFFICIAL_VALUE: 3.02 cents\nPERIOD: FY2025\n"
                         f"SOURCE_ORG: U.S. Mint\nSOURCE_URL: NONE\nCATCH: YES\nEXPLANATION: {why}")


@pytest.mark.parametrize("why", [
    PENNY,
    "I was unable to verify the figure.",
    "The figure could not be confirmed on an official page.",
    "The total is 4,000, according to a secondary source.",
])
def test_an_unconfirmed_answer_gives_no_verdict(why):
    f = fields(why)
    assert (f["verdict"], f["official_value"], f["explanation"], f["catch"]) == ("NO_EVIDENCE", "", UNCONFIRMED, "")


@pytest.mark.parametrize("why", [
    "Auditors could not verify $2 billion of the department's assets.",
    "World War I did not find its end until November 1918.",
    "The Mint's page gives 3.69 cents for fiscal year 2024.",
    "The agency has not confirmed the reports.",
])
def test_a_finding_about_the_world_keeps_its_verdict(why):
    f = fields(why)
    assert (f["verdict"], f["explanation"]) == ("MISLEADING", why)
