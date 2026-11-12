"""Financial events cannot escape before their owning state is committed."""

import pytest

from traderharness.core.live_feed import LiveFeed


def test_deferred_feed_events_publish_only_after_explicit_commit():
    feed = LiveFeed()
    journal = []
    feed.set_audit_sink(journal.append)
    with feed.defer_events() as pending:
        feed.push("order_placed", quantity=100)
        assert not journal
        assert feed.get_nowait() is None
        assert pending.events[0]["type"] == "order_placed"
        pending.commit()
    assert len(journal) == 1
    assert feed.get_nowait().data["quantity"] == 100


def test_failed_transaction_discards_uncommitted_events():
    feed = LiveFeed()
    with pytest.raises(OSError):
        with feed.defer_events():
            feed.push("order_placed", quantity=100)
            raise OSError("disk full")
    assert feed.get_nowait() is None
