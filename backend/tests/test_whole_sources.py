"""The whole-series loaders (evidence/sources/whole.py) and GovInfo's title
search (evidence/sources/govinfo.py), on the shapes their publishers return.
No request is made."""
import io
import zipfile
from datetime import date

import httpx
import pytest

from evidence import cache as cache_mod
from evidence.sources import SourceUnavailable, govinfo, whole


@pytest.fixture(autouse=True)
def own_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(cache_mod, "_CACHE_DIR", tmp_path)


def _answer(monkeypatch, **kw):
    seen = []

    async def fetch(source, url, params=None, headers=None, timeout=30.0):
        seen.append((source, url, params))
        return httpx.Response(200, **kw)
    monkeypatch.setattr(whole, "_fetch", fetch)
    return seen


async def test_eia_years_with_no_figure_are_left_out(monkeypatch):
    seen = _answer(monkeypatch, json={"response": {"data": [
        {"period": "2022", "value": "4289.9"}, {"period": "2023", "value": None}, {"period": "2024", "value": "4,300.1"}]}})
    assert await whole.eia_total("ELETPUS") == [(date(2022, 1, 1), 4289.9), (date(2024, 1, 1), 4300.1)]
    await whole.eia_total("ELETPUS")
    assert len(seen) == 1                       # the second reading came from the cache


async def test_something_that_is_not_data_is_an_outage(monkeypatch):
    _answer(monkeypatch, text="<html>down for maintenance</html>")
    with pytest.raises(SourceUnavailable):
        await whole.eia_total("CLETPUS")


async def test_apportionment_keeps_states_and_the_nation(monkeypatch):
    _answer(monkeypatch, text="Name,Geography Type,Year,Resident Population,Number of Representatives\n"
                              'Texas,State,2020,"29,145,505",38\nTexas,State,2010,"25,145,561",36\nSouth,Region,2020,"1",\n')
    assert await whole.apportionment() == {"Texas": {"2020": [29145505.0, 38.0], "2010": [25145561.0, 36.0]}}


async def test_debt_is_daily(monkeypatch):
    _answer(monkeypatch, text="record_date,tot_pub_debt_out_amt\n2022-01-31,30012386059238.29\n2022-02-01,null\n")
    assert await whole.debt_daily() == [(date(2022, 1, 31), 30012386059238.29)]


def test_a_year_given_twice_keeps_the_comparable_row():
    assert whole.read_uninsured([["Year", "All"], ["2016", "8.8"], ["20173", "8.8"], ["20174", "7.9"], ["2018", "8.5"]]) \
        == [(2016, 8.8), (2017, 7.9), (2018, 8.5)]


def test_only_the_all_races_block_is_read():
    row = lambda y, all_, child: [y, "330", "42", "1", str(all_), "0.2", "73", "10", "0.5", str(child), "0.4"]
    rows = [["ALL RACES"], row("2023", 12.9, 13.7), row("2022", 12.4, 12.4), ["WHITE"], row("2023", 11.0, 11.0)]
    assert whole.read_spm(rows, False) == [(2022, 12.4), (2023, 12.9)]


def test_a_sheet_is_read_by_column_position():
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", f"<sst {ns}><si><t>Year</t></si></sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData><row><c r="A1" t="s"><v>0</v></c>'
                                               f'<c r="C1"><v>7.9</v></c></row></sheetData></worksheet>')
    assert whole.sheet(buf.getvalue()) == [["Year", "", "7.9"]]
    assert whole.sheet(b"not a workbook") == []


# ---------------------------------------------------------------- GovInfo

def _bills(monkeypatch, *rows):
    async def search(name):
        return [{"packageId": p, "title": t} for p, t in rows]
    monkeypatch.setattr(govinfo, "_search", search)


async def test_the_bill_that_went_furthest_is_the_one_meant(monkeypatch):
    _bills(monkeypatch, ("BILLS-113s1535is", "Justice Against Sponsors of Terrorism Act"),
           ("BILLS-114s2040enr", "Justice Against Sponsors of Terrorism Act"),
           ("BILLS-114s2040es", "Justice Against Sponsors of Terrorism Act"))
    assert (await govinfo.bill_named("Justice Against Sponsors of Terrorism Act"))[:3] == (114, "s", 2040)


async def test_a_bill_that_was_only_introduced_is_not_chosen(monkeypatch):
    _bills(monkeypatch, ("BILLS-117hr1ih", "Freedom Act"), ("BILLS-118hr2ih", "Freedom Act"))
    assert await govinfo.bill_named("Freedom Act") is None


async def test_two_equal_bills_in_one_congress_settle_nothing(monkeypatch):
    _bills(monkeypatch, ("BILLS-117hr1eh", "Safe Roads Act"), ("BILLS-117s9es", "Safe Roads Act"))
    assert await govinfo.bill_named("Safe Roads Act") is None


async def test_a_name_is_matched_whole(monkeypatch):
    _bills(monkeypatch, ("BILLS-117hr1enr", "Clean Water for Rural Schools Act"))
    assert await govinfo.bill_named("Clean Water Act") is None
