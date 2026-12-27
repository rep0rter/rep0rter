"""Scoped JSON pages must never relabel a conflicting message."""
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from rep0rter.collectors import slack_archive as archive, slack_incremental as inc
from rep0rter.collectors.state import BudgetSession, Metrics, read_state, write_state
from rep0rter.store import Store


def transport(monkeypatch, *payloads):
    session = Mock(headers={})
    session.get.side_effect = [Mock(content=b'{}', json=Mock(return_value=p)) for p in payloads]
    monkeypatch.setattr(archive, 'sleep', lambda _: None)
    return BudgetSession(session, Metrics(), limit=len(payloads), interval=0)


@pytest.mark.parametrize('resuming', [False, True])
def test_conflicting_page_cannot_commit_events_or_progress(tmp_path, monkeypatch, caplog, resuming):
    monkeypatch.setattr(inc.time, 'time', lambda: 1000000)
    channel = archive.ChannelRow('C', 'public', '', '', 1, 3, None)
    monkeypatch.setattr(archive, 'fetch_channels', lambda _: [channel])
    prior = {'last_complete_ts': '890000', 'last_success': 985000, 'last_refresh': 985000}
    if resuming:
        prior.update(pending_lower='882800', pending_before='930000', pending_high='960000')
    valid = {'ts': '920000', 'channel': 'C', 'text': 'Synthetic update'}
    # A later edit must not mask the conflicting row during deduplication.
    bad = {'ts': '910000', 'channel': 'OFFLIST', 'text': 'do not log', 'user': {'id': 'U'}}
    edited = dict(valid, ts=bad['ts'], edited={'ts': '970000'})
    budget = transport(monkeypatch, {'messages': [valid]}, {'messages': [bad, edited, {'ts': '800000'}]})
    with Store(tmp_path / 'db') as store:
        with store.conn:
            write_state(store, 'slack:C', prior)
        assert inc.collect(store, session=budget) == 0
        state, health = read_state(store, 'slack:C'), read_state(store, 'slack:health')
        assert all(state[key] == value for key, value in prior.items())
        assert state.get('pending_before') == prior.get('pending_before')
        assert state['gap'] and not health['history_complete'] and not health['healthy']
        assert health['catch_up']['cursor_progressed_channels'] == health['catch_up']['completed_channels'] == 0
        assert not store.event_count() and not store.conn.execute('SELECT 1 FROM users').fetchone()
        assert 'OFFLIST' not in str(health) + caplog.text and 'do not log' not in caplog.text
        assert budget.metrics.requests == 2


@pytest.mark.parametrize('channel', ['OTHER', {'id': 'OTHER'}, {'name': 'C'}, None, 123, [], ''])
def test_unverified_channel_cannot_prove_an_older_head(monkeypatch, channel):
    budget = transport(monkeypatch, {'messages': []}, {'messages': [{'ts': '1', 'channel': channel}]})
    with pytest.raises(RuntimeError, match='channel'):
        inc.scan(budget, 'C', Decimal(2))
    assert budget.metrics.requests == 2


def test_conflicting_envelope_cannot_trigger_empty_verification(monkeypatch):
    budget = transport(monkeypatch, {'channel': {'id': 'OTHER'}, 'messages': []})
    with pytest.raises(RuntimeError, match='channel'):
        inc.scan(budget, 'C', Decimal(2))
    assert budget.metrics.requests == 1


def test_matching_or_omitted_channel_preserves_cross_channel_references(monkeypatch):
    rows = [{'ts': '4', 'channel': 'C', 'attachments': [{'channel_id': 'OTHER'}]},
            {'ts': '3', 'channel': {'id': 'C'}}, {'ts': '2'}]
    budget = transport(monkeypatch, {'channel': {'id': 'C'}, 'messages': rows})
    assert inc.scan(budget, 'C', Decimal(2)) == (rows, True, '', None)


def test_conflict_cannot_be_merged_into_a_root_or_legacy_message(monkeypatch):
    rows = [{'ts': '3', 'channel': 'OTHER'}, {'ts': '3', 'channel': 'C', 'edited': {'ts': '4'}}]
    budget = transport(monkeypatch, {'messages': rows}, {'messages': rows})
    with pytest.raises(RuntimeError, match='channel'):
        inc.refresh_root(budget, 'C', '3', {'C', 'OTHER'})
    with pytest.raises(RuntimeError, match='channel'):
        list(archive.iter_messages(budget, 'C', datetime.fromtimestamp(4, timezone.utc)))
    with pytest.raises(RuntimeError, match='channel'):
        archive.to_event(rows[0], 'C', {'C', 'OTHER'})
    assert budget.metrics.requests == 2
