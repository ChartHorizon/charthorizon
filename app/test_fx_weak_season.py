"""A weak season is shown at its currency on the Forex tab and counts for nothing there.

The page's own functions run in node; the tests are skipped without it. No network.
"""
from __future__ import annotations

import unittest

from test_focus_market import _js
from test_live_bar import NODE, _node

SETUP = (
    "const FX_CURRENCIES = { AUD: 'aud_fx', CAD: 'cad_fx' }, FX_INTEREST_RATE_SCORE_RANGE = 2,\n"
    "  FX_PAIR_MIN_SPREAD = 6;\n"
    "const esc = s => String(s), fxCurrencyHeat = () => '', fxInterestRateScore = () => 0,\n"
    "  fxInterestRates = () => ({}), _isCardMode = () => a[1].card, weakSeasonsShown = () => a[1].shown;\n"
    "const screenerData = a[0];\n"
    + _js("screener.js", "weakSeason")
    + _js("forex.js", "screenerScore", "roundScore", "fxStrengthRanking", "fxScoreLabel",
          "fxWeakSeasonMark", "fxBiasChip", "fxMaxScore", "fxMaxPairSpread", "fxFilterLegend"))


def page(rows, card=False, shown=True):
    """{currency: [score, chip]} and the legend, for these screener rows."""
    return _node(SETUP + "return { chips: Object.fromEntries(fxStrengthRanking().map(r =>\n"
                         "  [r.cur, [r.score, fxBiasChip(r)]])), legend: fxFilterLegend() };",
                 rows, {"card": card, "shown": shown})


def row(key, seasonal, weak, score):
    return {"key": key, "seasonal": seasonal, "seasonal_weak": weak, "score": score}


@unittest.skipUnless(NODE, "node is not installed")
class FxWeakSeasonTest(unittest.TestCase):
    ROWS = [row("aud_fx", "neutral", "bullish", 2), row("cad_fx", "neutral", "bearish", 0)]

    def test_the_chip_shows_it_and_says_it_does_not_count(self):
        chips = page(self.ROWS)["chips"]
        self.assertIn('class="fx-weak bull"', chips["AUD"][1])
        self.assertIn('aria-label="weak bullish season"', chips["AUD"][1])
        self.assertIn("Weak bullish season, not counted", chips["AUD"][1])
        self.assertIn('class="fx-weak bear"', chips["CAD"][1])

    def test_the_score_does_not_move(self):
        without = [dict(r, seasonal_weak=None) for r in self.ROWS]
        scores = lambda rows: {c: v[0] for c, v in page(rows)["chips"].items()}
        self.assertEqual(scores(self.ROWS), {"AUD": 2, "CAD": 0})
        self.assertEqual(scores(self.ROWS), scores(without))

    def test_no_mark_without_a_weak_season_or_beside_a_strong_one(self):
        chips = page([row("aud_fx", "bullish", "bullish", 3), row("cad_fx", "neutral", None, 0)])["chips"]
        for chip in (chips["AUD"][1], chips["CAD"][1]):
            self.assertNotIn("fx-weak", chip)
            self.assertNotIn("eak", chip)

    def test_the_switch_on_the_seasonals_tab_hides_it(self):
        off = page(self.ROWS, shown=False)
        self.assertNotIn("fx-weak", off["chips"]["AUD"][1])
        self.assertNotIn("fx-weak", off["legend"])
        self.assertIn("fx-weak", page(self.ROWS)["legend"])

    def test_the_exported_card_has_none(self):
        chip = page(self.ROWS, card=True)["chips"]["AUD"][1]
        self.assertNotIn("fx-weak", chip)
        self.assertNotIn("eak bullish", chip)


if __name__ == "__main__":
    unittest.main()
