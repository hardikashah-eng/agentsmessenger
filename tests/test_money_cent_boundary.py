"""Dollar amounts just under a cent are shown as a cent, never as "$0.0100"."""

import pytest

from agentsmessenger.caps import usd
from agentsmessenger.costs import money


@pytest.mark.parametrize("amount,out", [(0.00999, "$0.01"), (0.00995, "$0.01"), (0.009999, "$0.01"), (-0.00999, "$-0.01")])
def test_money_just_under_a_cent_shows_a_cent(amount, out):
    assert money(amount) == out


@pytest.mark.parametrize("amount,out", [(0.00999, "$0.01"), (0.00995, "$0.01"), (0.009999, "$0.01")])
def test_cap_usd_just_under_a_cent_shows_a_cent(amount, out):
    assert usd(amount) == out


@pytest.mark.parametrize("amount,out", [(0.0099, "$0.0099"), (0.009949, "$0.0099"), (0.0042, "$0.0042"), (0.01, "$0.01"),
                                        (0.024, "$0.024"), (0.99999, "$1.00"), (0, "$0"), (1234.5, "$1,234.50")])
def test_money_other_amounts_unchanged(amount, out):
    assert money(amount) == out


@pytest.mark.parametrize("amount,out", [(0.0099, "$0.0099"), (0.0042, "$0.0042"), (0.01, "$0.01"), (0.014, "$0.01"),
                                        (0.99999, "$1.00"), (0, "$0.00"), (2, "$2.00"), (1234.5, "$1,234.50")])
def test_cap_usd_other_amounts_unchanged(amount, out):
    assert usd(amount) == out


def test_no_amount_formats_as_a_four_place_cent():
    for i in range(9_900, 10_001):  # $0.009900 to $0.010000 in steps of a millionth of a dollar
        amount = i / 1_000_000
        assert not money(amount).endswith("0.0100") and not usd(amount).endswith("0.0100")
