"""The limits the parsers of all three mounts share, as tables: one rule, every field it guards.

Integer bounds, the length of an id list, closed vocabularies and the shape of an entity id. Each
row names a field of a real tool; a new bounded field is a new row, not a new test.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from haso_house.domain import EntryPoint, InvalidValueError
from haso_mcp.arguments import (
    parse_act,
    parse_entity_get,
    parse_find,
    parse_handle_utterance,
    parse_history,
    parse_notes_search,
    parse_policy_explain,
    parse_query,
    parse_registry_list,
    parse_tail,
)
from tests.mcp_plumbing.documented_calls import documented, without

E = EntryPoint


type Bounded = tuple[Callable[[object], int], str, int, int]
"""One integer field: what a call holding this value builds, the field's path, its bounds."""

INTEGERS: dict[str, Bounded] = {
    "find.limit": (lambda v: parse_find({"limit": v}).limit, "arguments.limit", 1, 8),
    "query.period_hours": (
        lambda v: parse_query(documented(E.QUERY, period_hours=v)).period_hours,
        "arguments.period_hours",
        1,
        168,
    ),
    "registry_list.limit": (
        lambda v: parse_registry_list({"kind": "areas", "limit": v}).limit,
        "arguments.limit",
        1,
        200,
    ),
    "system_log.limit": (lambda v: parse_tail({"limit": v}).limit, "arguments.limit", 1, 200),
    "history.period_hours": (
        lambda v: parse_history(documented(E.HISTORY, period_hours=v)).period_hours,
        "arguments.period_hours",
        1,
        168,
    ),
    "notes_search.limit": (
        lambda v: parse_notes_search({"query": "boiler", "limit": v}).limit,
        "arguments.limit",
        1,
        5,
    ),
}


@pytest.mark.parametrize("field", list(INTEGERS))
def test_an_integer_field_accepts_its_edges_and_refuses_everything_outside_them(field: str) -> None:
    built, path, least, most = INTEGERS[field]

    assert (built(least), built(most)) == (least, most)
    whole = built(float(most))
    assert (whole, type(whole)) == (most, int), "8.0 is an integer to the published JSON Schema"
    outside = [least - 1, -1, most + 1, most + 0.5, float(most + 1), float("nan"), float("inf")]
    for wrong in [*outside, str(most), True, False, None, [most]]:
        # The parser's own words, path included, and never the value.
        with pytest.raises(InvalidValueError, match=rf"^{path} must be (an integer|\d+ to \d+)$"):
            built(wrong)


def _act_on(ids: list[str]) -> tuple[object, ...]:
    return parse_act(documented(E.ACT, targets={"entity_ids": ids})).targets.entity_ids


ID_LISTS: dict[str, tuple[Callable[[list[str]], tuple[object, ...]], int]] = {
    "act": (_act_on, 64),  # the highest cap any policy can state; the cap in force is policy's
    "query": (lambda ids: parse_query(documented(E.QUERY, entity_ids=ids)).targets.entity_ids, 8),
    "history": (lambda ids: parse_history({"entity_ids": ids}).entity_ids, 8),
}


@pytest.mark.parametrize("tool", list(ID_LISTS))
def test_an_id_list_holds_as_many_ids_as_documented_and_not_one_more(tool: str) -> None:
    # More targets than any policy allows are refused, never trimmed: that starts here.
    parse, most = ID_LISTS[tool]
    ids = [f"light.spot_{number}" for number in range(most + 1)]

    assert len(parse(ids[:most])) == most
    with pytest.raises(InvalidValueError, match=rf"entity_ids must hold \d+ to {most} entity ids"):
        parse(ids)


LANGUAGES: dict[str, Callable[[str], str]] = {
    "handle_utterance": lambda tag: (
        parse_handle_utterance(documented(E.HANDLE_UTTERANCE, language=tag)).language
    ),
    "policy_explain": lambda tag: (
        parse_policy_explain(
            {"client": "kitchen-node", "utterance": "lights off", "language": tag}
        ).language
    ),
}


@pytest.mark.parametrize("tool", list(LANGUAGES))
def test_a_language_is_a_tag_and_no_text_of_any_length(tool: str) -> None:
    # It goes to Home Assistant beside every sentence.
    assert LANGUAGES[tool]("e" * 35) == "e" * 35
    with pytest.raises(InvalidValueError, match=r"arguments\.language must be 0 to 35 characters"):
        LANGUAGES[tool]("e" * 36)


VOCABULARIES: dict[str, tuple[E, Callable[[dict[str, object]], object], str]] = {
    "query.kind": (E.QUERY, parse_query, "kind must be one of: state, last_changed"),
    "registry_list.kind": (
        E.REGISTRY_LIST,
        parse_registry_list,
        "kind must be one of: entities, areas, clients",
    ),
}


@pytest.mark.parametrize("word", ["Entities", 3], ids=["another-word", "not-a-word"])
@pytest.mark.parametrize("field", list(VOCABULARIES))
def test_a_word_outside_a_closed_vocabulary_is_refused_with_the_words_that_exist(
    field: str, word: object
) -> None:
    tool, parse, rule = VOCABULARIES[field]

    with pytest.raises(InvalidValueError, match=rule):
        parse(documented(tool, kind=word))
    with pytest.raises(InvalidValueError, match="kind is required"):
        parse(without(tool, "kind"))


@pytest.mark.parametrize(
    "entity_id",
    ["light.*", "all", "Lounge Blind", "light.a\n", 7, ["cover.lounge_blind"]],
    ids=["a-pattern", "all", "a-name", "a-line-break", "a-number", "a-list"],
)
def test_a_malformed_entity_id_is_refused_wherever_one_is_read(entity_id: object) -> None:
    # One concrete entity or nothing: no pattern, no name, no list where one id belongs. Which
    # TEXT is an entity id is the domain's rule (tests/domain); here each kind of thing is tried.
    with pytest.raises(InvalidValueError, match=r"entity_ids\[\] must be an entity id"):
        parse_act(documented(E.ACT, targets={"entity_ids": [entity_id]}))
    with pytest.raises(InvalidValueError, match=r"entity_ids\[\] must be an entity id"):
        parse_query(documented(E.QUERY, entity_ids=[entity_id]))
    with pytest.raises(InvalidValueError, match=r"entity_ids\[\] must be an entity id"):
        parse_history({"entity_ids": [entity_id]})
    with pytest.raises(InvalidValueError, match=r"^arguments\.entity_id must be an entity id"):
        parse_entity_get({"entity_id": entity_id})
