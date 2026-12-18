import pytest

import walt_bot
from llm_research import Research
from walt_bot import Opportunity


def research(sentiment="neutral", consensus="STRONG", **kwargs):
    return Research("BTC", None, sentiment, "", 0.5, "", consensus=consensus,
                    vendor_alignment="both_agree", **kwargs)


# P1-5 (keputusan pemilik 2026-12-18): riset yang hilang/basi HANYA memblokir SAHAM (E3).
# Crypto/komoditas TIDAK diblokir — komentar desain "riset yang hilang untuk crypto TIDAK
# memblokir" kini diimplementasikan: AI hanya boleh menurunkan, tidak memblokir.
@pytest.mark.parametrize("asset,source,expect", [
    ("BTC", "funding", "GO"),
    ("XAU", "funding", "GO"),
    ("BTC", "price_forecast", "GO"),
    ("NVDA", "funding", "SKIP"),
    ("NVDA", "price_forecast", "SKIP"),
])
@pytest.mark.parametrize("result", [
    None,
    research("unknown", "NONE", voter_failures=["qwen", "gemini"]),
    research("unknown", "STRONG"),
    research("neutral", "NO_DATA"),
])
def test_riset_hilang_hanya_memblokir_saham(asset, source, result, expect):
    opp = Opportunity(contract_id=1, base_asset=asset, funding_daily=0.01,
                      volume_24h=5e8, max_leverage=2, side="long",
                      signal_source=source)
    verdict, reason, multiplier = walt_bot.decide_go_nogo(opp, result)
    if expect == "SKIP":
        assert verdict == "SKIP"
        assert multiplier == 0.0
        assert "riset" in reason
    else:
        assert verdict == "GO"
        assert multiplier == 1.0


def test_cached_research_without_voter_count_remains_usable():
    opp = Opportunity(contract_id=1, base_asset="BTC", funding_daily=0.01,
                      volume_24h=5e8, max_leverage=2, side="long")
    assert walt_bot.decide_go_nogo(opp, research())[0] == "GO"
