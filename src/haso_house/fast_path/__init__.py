"""The fast path's front half: from a sentence to a concrete plan, without executing anything.

`recogniser` asks Home Assistant what a sentence WOULD do and receives candidates; `intent_table`
lists, per supported intent, the filters the stock handler applies (domains, features, states) so
that candidates can be narrowed to what would really be acted on. The result is a `FastPathPlan`
with explicit entities, which then meets the same policy engine and executor as any other request.
"""
