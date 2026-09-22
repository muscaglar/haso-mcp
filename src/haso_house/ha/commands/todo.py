"""The reply of `todo.get_items`, whose summaries anybody who shares the list wrote.

UNVERIFIED against a real Home Assistant. Assumed shape of the result of the service call:
`{"response": {<entity id>: {"items": [row, ...]}}}`, a row holding `summary`, `uid` and `status`
(`needs_action` for an open item). The envelope must be exactly that, or the reply is loud
(`HaDecodeError`): "the list is empty" is an answer a person acts on. The ROWS are never trusted
and never loud: `open_todo_items` of the domain keeps a clean summary and the uid, nothing else.
"""

from __future__ import annotations

from collections.abc import Sequence

from haso_house.domain import GetTodoItems, JsonValue, TodoItem, open_todo_items
from haso_house.ha.commands.json_fields import as_list, as_object


def open_items_from(request: GetTodoItems, results: Sequence[JsonValue]) -> tuple[TodoItem, ...]:
    """Return the asked list's open items, in Home Assistant's order."""
    reply = as_object(results[0], "the to-do reply")
    answers = as_object(reply.get("response"), "the to-do response")
    answer = as_object(answers.get(request.entity_id), "the to-do list's answer")
    return open_todo_items(as_list(answer.get("items"), "the items"))
