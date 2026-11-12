from decimal import Decimal

import pytest

from traderharness.core.live_feed import LiveFeed


def test_live_feed_forwards_complete_frozen_web_event_protocol():
    feed = LiveFeed()
    event_types = [
        "run_start",
        "loading_data",
        "day_start",
        "phase_change",
        "committee_memo",
        "llm_response",
        "tool_call",
        "order_placed",
        "day_end",
        "run_end",
    ]

    for event_type in event_types:
        feed.event_bus.emit(event_type, marker=event_type)

    events = feed.drain()
    assert [event.type for event in events] == event_types
    assert [event.data["marker"] for event in events] == event_types


def test_live_feed_recursively_normalizes_decimal_and_dates_for_websocket_json():
    from datetime import date

    feed = LiveFeed()
    feed.push(
        "tool_call",
        nested={
            "price": Decimal("10.25"),
            "dates": [date(2024, 3, 4)],
        },
    )

    event = feed.get_nowait()
    assert event.data == {
        "nested": {
            "price": 10.25,
            "dates": ["2024-03-04"],
        }
    }


def test_audit_sink_receives_events_even_when_display_queue_is_full():
    feed = LiveFeed(maxsize=1)
    journal = []
    feed.set_audit_sink(journal.append)
    feed.push("paper_clock", state="working")
    feed.event_bus.emit("conditional_order", event_type="triggered")
    feed.push("order_placed", quantity=100)
    assert [event.type for event in journal] == ["paper_clock", "conditional_order", "order_placed"]
    assert feed.dropped_display_events == 2


def test_audit_failure_is_visible_to_the_runner_even_through_event_bus():
    feed = LiveFeed()

    def fail(event):
        raise OSError("disk full")

    feed.set_audit_sink(fail)
    feed.event_bus.emit("order_placed", quantity=100)
    with pytest.raises(RuntimeError, match="disk full"):
        feed.check_health()
    assert feed.done
