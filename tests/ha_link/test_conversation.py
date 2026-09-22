"""The numbered conversation over one connection: order out, pairing back, and how it ends."""

from __future__ import annotations

import asyncio
import gc
import weakref
from collections.abc import Awaitable
from typing import Any

import pytest

from haso_house.domain import HaConnectionId, JsonObject, JsonValue
from haso_house.ha import PeerClosedError, TransportError
from haso_house.ha.link import Conversation
from haso_house.ports import HaRequestFailedError, HouseUnavailableError
from haso_house.testing import FakeClock


class WiredConnection:
    """A connection whose incoming frames a test feeds by hand."""

    def __init__(self) -> None:
        self.sent: list[JsonObject] = []
        self.incoming: asyncio.Queue[JsonObject | TransportError] = asyncio.Queue()
        self.send_fails = False

    async def send(self, frame: JsonObject) -> None:
        if self.send_fails:
            raise TransportError("the wire is cut")
        self.sent.append(frame)

    async def receive(self) -> JsonObject:
        item = await self.incoming.get()
        if isinstance(item, TransportError):
            raise item
        return item

    async def close(self) -> None:
        return None

    def reply(self, message_id: int, result: JsonValue) -> None:
        self.incoming.put_nowait(
            {"id": message_id, "type": "result", "success": True, "result": result}
        )


def conversation() -> tuple[Conversation, WiredConnection, list[JsonObject]]:
    wire = WiredConnection()
    return Conversation(wire, HaConnectionId("connection-1")), wire, []


async def settle() -> None:
    await FakeClock().settle()


async def soon[ResultT](work: Awaitable[ResultT]) -> ResultT:
    """Await something that must finish at once: a regression is a red test, not a hung run."""
    return await asyncio.wait_for(work, timeout=1)


REFUSAL: JsonObject = {
    "id": 2,
    "type": "result",
    "success": False,
    "error": {"code": "not_found", "message": "?"},
}


async def test_results_come_back_in_frame_order_however_the_replies_arrive() -> None:
    talk, wire, others = conversation()
    receiver = asyncio.ensure_future(talk.receive_until_over(others.append))
    exchange = asyncio.ensure_future(talk.exchange([{"type": "a"}, {"type": "b"}, {"type": "c"}]))
    await settle()

    wire.reply(3, "third")
    wire.reply(1, "first")
    wire.incoming.put_nowait({"id": 9, "type": "event", "event": {}})
    wire.reply(2, "second")

    assert await soon(exchange) == ["first", "second", "third"]
    assert wire.sent == [{"type": "a", "id": 1}, {"type": "b", "id": 2}, {"type": "c", "id": 3}]
    assert others == [{"id": 9, "type": "event", "event": {}}]
    receiver.cancel()
    await asyncio.gather(receiver, return_exceptions=True)


async def test_an_exchange_of_nothing_answers_nothing_and_sends_nothing() -> None:
    talk, wire, _ = conversation()

    assert await talk.exchange([]) == []
    assert wire.sent == []


async def test_one_refused_frame_fails_the_whole_exchange_with_its_code() -> None:
    talk, wire, others = conversation()
    receiver = asyncio.ensure_future(talk.receive_until_over(others.append))
    exchange = asyncio.ensure_future(talk.exchange([{"type": "a"}, {"type": "b"}]))
    await settle()

    wire.incoming.put_nowait(REFUSAL)

    with pytest.raises(HaRequestFailedError) as failure:
        await soon(exchange)
    assert failure.value.code == "not_found"
    wire.reply(1, "too late to matter")
    await settle()
    assert not receiver.done()
    receiver.cancel()
    await asyncio.gather(receiver, return_exceptions=True)


async def test_a_send_that_fails_is_reported_as_the_house_being_unavailable() -> None:
    talk, wire, _ = conversation()
    wire.send_fails = True

    with pytest.raises(HouseUnavailableError):
        await talk.exchange([{"type": "a"}])


@pytest.mark.parametrize("ending", [PeerClosedError("closed"), TransportError("failed")])
async def test_the_end_of_the_connection_fails_what_is_in_flight_and_refuses_what_comes_after(
    ending: TransportError,
) -> None:
    talk, wire, others = conversation()
    receiver = asyncio.ensure_future(talk.receive_until_over(others.append))
    answered = asyncio.ensure_future(talk.exchange([{"type": "a"}]))
    in_flight = asyncio.ensure_future(talk.exchange([{"type": "b"}]))
    await settle()

    wire.reply(1, "made it")  # settled, but its asker has not run again before the end
    wire.incoming.put_nowait(ending)

    with pytest.raises(type(ending)):
        await soon(receiver)
    assert await soon(answered) == ["made it"]
    with pytest.raises(HouseUnavailableError, match="dropped mid-request"):
        await soon(in_flight)
    with pytest.raises(HouseUnavailableError, match="has ended"):
        await soon(talk.exchange([{"type": "c"}]))
    assert wire.sent == [{"type": "a", "id": 1}, {"type": "b", "id": 2}]


async def test_no_asker_is_left_behind_however_an_exchange_ends() -> None:
    talk, wire, others = conversation()
    receiver = asyncio.ensure_future(talk.receive_until_over(others.append))
    answered = asyncio.ensure_future(talk.exchange([{"type": "a"}]))
    refused = asyncio.ensure_future(talk.exchange([{"type": "b"}]))
    abandoned = asyncio.ensure_future(talk.exchange([{"type": "c"}, {"type": "d"}]))
    await settle()
    assert talk.in_flight == 4

    wire.reply(1, "done")
    wire.incoming.put_nowait(REFUSAL)
    abandoned.cancel()  # what running out of the caller's time does
    await soon(asyncio.gather(answered, refused, abandoned, return_exceptions=True))

    assert talk.in_flight == 0  # or a connection that lives for weeks keeps one future a frame
    wire.reply(3, "too late: nobody is waiting, and it is nobody else's business either")
    await settle()
    assert others == []
    assert not receiver.done()
    receiver.cancel()
    await asyncio.gather(receiver, return_exceptions=True)


async def test_a_reply_that_lands_in_the_moment_its_asker_gives_up_does_not_end_the_receiver() -> (
    None
):
    # A slow Home Assistant answers around the caller's deadline. Giving up cancels the asker AT
    # ONCE, and it stays registered until the exchange runs again: the reply finds it cancelled.
    talk, wire, others = conversation()
    receiver = asyncio.ensure_future(talk.receive_until_over(others.append))
    gave_up = asyncio.ensure_future(talk.exchange([{"type": "a"}]))
    await settle()

    wire.reply(1, "a moment too late")
    gave_up.cancel()  # what running out of the caller's time does, in the same turn of the loop
    await settle()

    assert gave_up.cancelled()
    assert not receiver.done(), "or the link is down until the process is restarted"
    following = asyncio.ensure_future(talk.exchange([{"type": "b"}]))
    await settle()
    wire.reply(2, "answered")
    assert await soon(following) == ["answered"]
    assert others == []
    receiver.cancel()
    await asyncio.gather(receiver, return_exceptions=True)


async def test_cancelling_the_receiver_also_fails_what_is_in_flight() -> None:
    talk, _, others = conversation()
    receiver = asyncio.ensure_future(talk.receive_until_over(others.append))
    in_flight = asyncio.ensure_future(talk.exchange([{"type": "a"}]))
    await settle()

    receiver.cancel()
    await asyncio.gather(receiver, return_exceptions=True)

    with pytest.raises(HouseUnavailableError):
        await soon(in_flight)


class SlowWire(WiredConnection):
    """A connection whose FIRST send takes a while, as a full socket buffer makes a real one."""

    def __init__(self) -> None:
        super().__init__()
        self.unblocked = asyncio.Event()
        self.calls = 0

    async def send(self, frame: JsonObject) -> None:
        self.calls += 1
        if self.calls == 1:
            await self.unblocked.wait()
        await super().send(frame)


async def test_a_slow_send_cannot_be_overtaken_by_a_later_number() -> None:
    # Home Assistant refuses an id that is not higher than the last one it saw.
    wire = SlowWire()
    talk = Conversation(wire, HaConnectionId("connection-1"))
    first = asyncio.ensure_future(talk.exchange([{"type": "a"}]))
    await settle()
    second = asyncio.ensure_future(talk.exchange([{"type": "b"}]))
    await settle()

    wire.unblocked.set()
    await settle()

    assert wire.sent == [{"type": "a", "id": 1}, {"type": "b", "id": 2}]
    for exchange in (first, second):
        exchange.cancel()
    await asyncio.gather(first, second, return_exceptions=True)


async def _a_send_dies_on_a_connection_that_just_dropped() -> None:
    """Fail an asker from the receiving side, then let its send fail too: nobody awaits it."""
    wire = SlowWire()
    talk = Conversation(wire, HaConnectionId("connection-1"))
    receiver = asyncio.ensure_future(talk.receive_until_over(lambda _: None))
    exchange = asyncio.ensure_future(talk.exchange([{"type": "a"}]))
    await settle()

    wire.incoming.put_nowait(TransportError("the wire is cut"))  # fails the asker first
    await settle()
    wire.send_fails = True
    wire.unblocked.set()

    with pytest.raises(HouseUnavailableError):
        await soon(exchange)
    await soon(asyncio.gather(receiver, return_exceptions=True))


async def test_a_wire_that_dies_during_a_send_leaves_no_failure_unretrieved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Python logs "Future exception was never retrieved", at error level, when such a future is
    # garbage-collected. So the scenario runs in a coroutine of its own, whose frames are gone
    # afterwards, and the test first proves that every future it made WAS collected: a future
    # that is still alive has not had its chance to complain.
    loop = asyncio.get_running_loop()
    complaints: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _, context: complaints.append(context))
    made: list[weakref.ref[asyncio.Future[Any]]] = []
    create_future = loop.create_future

    def remembered() -> asyncio.Future[Any]:
        future = create_future()
        made.append(weakref.ref(future))
        return future

    monkeypatch.setattr(loop, "create_future", remembered)

    await _a_send_dies_on_a_connection_that_just_dropped()
    await settle()  # the loop still holds the finished tasks in wake-ups it has not yet run
    gc.collect()

    assert len(made) >= 2, "the asker and whatever the wire waited on"
    assert [future() for future in made] == [None] * len(made)
    assert complaints == []
