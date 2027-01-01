"""The policy rates when the BIS API is down: the bulk file stands in. No network."""
from __future__ import annotations

import contextlib
import io
import unittest
import urllib.error
import zipfile
from datetime import date
from unittest import mock

import fx_rates
import net_tls

TODAY = date(2027, 1, 1)
HEADER = ("STRUCTURE,STRUCTURE_ID,ACTION,FREQ:Frequency,REF_AREA:Reference area,"
          "TIME_PERIOD:Time period or range,OBS_VALUE:Observation Value,"
          "UNIT_MEASURE:Unit of measure,COMPILATION:Compilation")
NAMES = {"US": "United States", "GB": "United Kingdom", "XM": "Euro area", "JP": "Japan",
         "CH": "Switzerland", "AU": "Australia", "CA": "Canada", "NZ": "New Zealand",
         "BR": "Brazil"}


def row(area, day, value, freq="D: Daily"):
    return (f"dataflow,BIS:WS_CBPOL(1.0): Central bank policy rates,I,{freq},"
            f"{area}: {NAMES[area]},{day},{value},368: Per cent per year,"
            f'"From 1999 onwards: target rate, overnight"')


def board(**changes):
    """Two daily readings per bank; `changes` replaces the rows of an area."""
    rows = {a: [row(a, "2026-12-17", 2.0), row(a, "2026-12-18", 2.5)]
            for a in fx_rates.CURRENCY_TO_AREA.values()}
    rows.update(changes)
    return [line for lines in rows.values() for line in lines]


def zipped(lines):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("WS_CBPOL_csv_flat.csv", "\n".join([HEADER] + lines) + "\n")
    return buf.getvalue()


API_CSV = "FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\n" + "".join(
    f"D,{a},2026-12-17,3.0\nD,{a},2026-12-18,3.25\n"
    for a in fx_rates.CURRENCY_TO_AREA.values())


class Bis:
    """urlopen for both BIS hosts; None stands for a 503."""

    def __init__(self, api=None, bulk=None):
        self.answers = {"stats.bis.org": api, "data.bis.org": bulk}
        self.asked = []
        self.contexts = []

    def __call__(self, req, timeout=None, context=None):
        self.asked.append(req.host)
        self.contexts.append(context)
        body = self.answers[req.host]
        if body is None:
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)
        return contextlib.closing(io.BytesIO(body))


def fetch(bis, previous=None):
    with mock.patch("urllib.request.urlopen", bis), \
            contextlib.redirect_stdout(io.StringIO()) as out:
        rates = fx_rates.fetch_fx_rates(previous, today=TODAY)
    return rates, out.getvalue()


class BulkFallbackTest(unittest.TestCase):
    def test_api_down_reads_the_bulk_file(self):
        bis = Bis(bulk=zipped(board(JP=[row("JP", "2026-12-18", 1.25),
                                        row("JP", "2026-12-21", 1.5)])))
        rates, out = fetch(bis)
        self.assertIsNotNone(rates, out)
        self.assertEqual(set(rates), set(fx_rates.CURRENCY_TO_AREA))
        self.assertEqual((rates["JPY"]["rate"], rates["JPY"]["display"], rates["JPY"]["asOf"]),
                         (1.5, "1.50%", "2026-12-21"))
        self.assertIn("bulk file", out)
        self.assertIn("503", out)

    def test_api_up_never_asks_for_the_bulk_file(self):
        bis = Bis(api=API_CSV.encode(), bulk=zipped(board()))
        rates, _ = fetch(bis)
        self.assertEqual(rates["EUR"]["rate"], 3.25)
        self.assertEqual(bis.asked, ["stats.bis.org"])

    def test_only_daily_readings_of_the_eight_banks_count(self):
        lines = board(JP=[row("JP", "2026-12-18", 1.25), row("JP", "2026-12-21", 1.5),
                          row("JP", "2026-12-22", "NaN"),
                          row("JP", "2026-12", 9.0, freq="M: Monthly")])
        rates, out = fetch(Bis(bulk=zipped(lines + [row("BR", "2026-12-21", 15.0)])))
        self.assertIsNotNone(rates, out)
        self.assertEqual((rates["JPY"]["rate"], rates["JPY"]["asOf"]), (1.5, "2026-12-21"))
        self.assertEqual(len(rates), 8)

    def test_looks_back_as_far_as_the_api_request(self):
        # The file begins in 1946; a rate held since before the window carries the window's
        # first reading as its date, as it does in the API's answer.
        held = [row("CH", "2021-12-31", 1.0), row("CH", "2022-01-01", 0.5),
                row("CH", "2026-12-21", 0.5)]
        rates, out = fetch(Bis(bulk=zipped(board(CH=held))))
        self.assertIsNotNone(rates, out)
        self.assertEqual(rates["CHF"]["asOf"], "2022-01-01")

    def test_an_older_file_does_not_take_back_a_newer_decision(self):
        stored = {c: {"rate": 1.0, "asOf": "2026-01-01"} for c in fx_rates.CURRENCY_TO_AREA}
        stored["JPY"] = {"rate": 1.5, "asOf": "2026-12-21"}
        rates, out = fetch(Bis(bulk=zipped(board())), previous=stored)
        self.assertIsNotNone(rates, out)
        self.assertEqual(rates["JPY"], stored["JPY"])
        self.assertEqual((rates["EUR"]["rate"], rates["EUR"]["asOf"]), (2.5, "2026-12-18"))

    def test_the_api_may_correct_a_stored_rate(self):
        stored = {c: {"rate": 9.0, "asOf": "2026-12-30"} for c in fx_rates.CURRENCY_TO_AREA}
        rates, _ = fetch(Bis(api=API_CSV.encode()), previous=stored)
        self.assertEqual(rates["JPY"]["rate"], 3.25)

    def test_nothing_is_returned_when_both_fail(self):
        whole = zipped(board())
        for name, bulk in (("503", None), ("not a zip", b"<html>"), ("cut off", whole[:200]),
                           ("a bank missing", zipped(board(JP=[])))):
            with self.subTest(name):
                rates, out = fetch(Bis(bulk=bulk))
                self.assertIsNone(rates)
                self.assertIn("keeping previous values", out)

    def test_both_requests_use_the_shared_trust_store(self):
        bis = Bis()
        fetch(bis)
        self.assertEqual(bis.asked, ["stats.bis.org", "data.bis.org"])
        for context in bis.contexts:
            self.assertIs(context, net_tls.https_context())


if __name__ == "__main__":
    unittest.main()
