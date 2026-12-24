"""`amsg add` prompts: a typed number that isn't a plain number is asked again, never a crash."""
# pylint: disable=protected-access  # the prompts are private helpers of the wizard; these tests pin them directly

import pytest

from agentsmessenger import wizard

OPTIONS = {"a": {"label": "Alpha"}, "b": {"label": "Beta"}, "c": {"label": "Gamma"}}


def _asker(*answers):
    replies = iter(answers)
    return lambda _prompt: next(replies)


@pytest.mark.parametrize("bad", ["²", "¹", "①", "0", "4", "-1", "+1", "1_0", pytest.param("9" * 5000, id="5000-nines")])
def test_choose_asks_again_after_a_number_it_cannot_use(bad, capsys):
    assert wizard._choose("Pick", OPTIONS, _asker(bad, "2")) == "b"
    assert "1. Alpha" in capsys.readouterr().out


def test_choose_reads_other_scripts_decimal_digits():
    assert wizard._choose("Pick", OPTIONS, _asker("٣")) == "c"  # Arabic-Indic three


def test_choose_still_takes_a_key_by_name():
    assert wizard._choose("Pick", OPTIONS, _asker("a")) == "a"


def test_choose_many_skips_numbers_it_cannot_use():
    assert wizard._choose_many("Pick", OPTIONS, ["a"], _asker("², 3, ①")) == ["c"]


def test_choose_many_falls_back_to_default_when_nothing_is_usable():
    assert wizard._choose_many("Pick", OPTIONS, ["a"], _asker("²")) == ["a"]
    assert wizard._choose_many("Pick", OPTIONS, ["a"], _asker("9" * 5000)) == ["a"]


def test_choose_many_picks_each_option_once_in_typed_order():
    assert wizard._choose_many("Pick", OPTIONS, ["a"], _asker("3,1,3, 1")) == ["c", "a"]


def test_pick_maps_numbers_to_keys():
    keys = list(OPTIONS)
    assert [wizard._pick(x, keys) for x in ("1", "3", "03", "", "x")] == ["a", "c", "c", None, None]
