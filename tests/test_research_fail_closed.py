import pytest

import walt_bot
from llm_research import Research
from walt_bot import Opportunity


def research(sentiment="neutral", consensus="STRONG", **kwargs):
    return Research("BTC", None, sentiment, "", 0.5, "", consensus=consensus,
                    vendor_alignment="both_agree", **kwargs)


@pytest.mark.parametrize("asset,source", [
    ("BTC", "funding"), ("XAU", "funding"), ("NVDA", "funding"),
    ("BTC", "price_forecast"), ("NVDA", "price_forecast"),
])
@pytest.mark.parametrize("result", [
    None,
    research("unknown", "NONE", voter_failures=["qwen", "gemini"]),
    research("unknown", "STRONG"),
    research("neutral", "NO_DATA"),
])
def test_unavailable_research_blocks_entry(asset, source, result):
    opp = Opportunity(contract_id=1, base_asset=asset, funding_daily=0.01,
                      volume_24h=5e8, max_leverage=2, side="long",
                      signal_source=source)
    verdict, reason, multiplier = walt_bot.decide_go_nogo(opp, result)
    assert verdict == "SKIP"
    assert multiplier == 0.0
    assert "riset" in reason


def test_cached_research_without_voter_count_remains_usable():
    opp = Opportunity(contract_id=1, base_asset="BTC", funding_daily=0.01,
                      volume_24h=5e8, max_leverage=2, side="long")
    assert walt_bot.decide_go_nogo(opp, research())[0] == "GO"
