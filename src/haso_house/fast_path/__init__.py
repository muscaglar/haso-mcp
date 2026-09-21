"""The fast path's front half: from a sentence to a concrete plan, without executing anything.

`planner` holds the `Recogniser`, which asks Home Assistant what a sentence WOULD do and receives
candidates, and the `FastPathPlanner`, which narrows them and settles where the sentence was meant.
`intent_table` lists, per supported intent, the filters the stock handler applies (domains,
features, states); adding an intent means adding a row there. The result is a `FastPathPlan` with
explicit entities, which then meets the same policy engine and executor as any other request.
"""

from haso_house.fast_path.intent_table import INTENT_TABLE, IntentRow, narrow
from haso_house.fast_path.planner import MAX_FAST_PATH_WORDS, FastPathPlanner, Recogniser

__all__ = [
    "INTENT_TABLE",
    "MAX_FAST_PATH_WORDS",
    "FastPathPlanner",
    "IntentRow",
    "Recogniser",
    "narrow",
]
