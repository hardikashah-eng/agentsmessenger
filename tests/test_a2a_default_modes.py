"""Card-level default media types are read in both spellings: defaultInputModes and default_input_modes."""

from agentsmessenger.capability_cards import card_from_a2a, skill_to_a2a, skills_from_a2a

SNAKE_CARD = {
    "name": "Report Writer", "description": "Turns data into reports.",
    "default_input_modes": ["text/csv", "application/json"], "default_output_modes": ["application/pdf"],
    "skills": [
        {"id": "write-report", "name": "Write a report"},
        {"id": "summarize", "name": "Summarize", "input_modes": ["text/plain"], "output_modes": ["text/markdown"]},
    ],
}


def test_snake_case_card_defaults_fill_skills_without_their_own_modes():
    skills = skills_from_a2a(SNAKE_CARD)
    assert [s.id for s in skills] == ["write-report", "summarize"]
    assert skills[0].input_modes == ["text/csv", "application/json"]
    assert skills[0].output_modes == ["application/pdf"]


def test_a_skills_own_modes_still_win_over_snake_case_defaults():
    skills = skills_from_a2a(SNAKE_CARD)
    assert skills[1].input_modes == ["text/plain"]
    assert skills[1].output_modes == ["text/markdown"]


def test_camel_case_defaults_win_when_a_card_has_both_spellings():
    card = {"defaultInputModes": ["text/plain"], "default_input_modes": ["text/csv"],
            "defaultOutputModes": ["text/html"], "default_output_modes": ["application/pdf"],
            "skills": [{"id": "browse"}]}
    skill = skills_from_a2a(card)[0]
    assert skill.input_modes == ["text/plain"]
    assert skill.output_modes == ["text/html"]


def test_imported_snake_case_card_shows_its_modes_again_on_the_way_out():
    imported = card_from_a2a(SNAKE_CARD)
    first = imported["skills"][0]
    out = skill_to_a2a(first, first.id, "report-writer")
    assert out["inputModes"] == ["text/csv", "application/json"]
    assert out["outputModes"] == ["application/pdf"]
