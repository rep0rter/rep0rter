"""Synthetic public-archive windows; no production state or transports."""
import html
import json
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from rep0rter.collectors import slack_incremental as inc
from rep0rter.collectors.state import BudgetExceeded, BudgetSession, Metrics, read_state, write_state
from rep0rter.store import Store


LOWER = Decimal('1789500000')
NEW = '1789571778.900005'
OLD = '1789571777.383129'
HIGH = '1789586177.383129'
LATE = '1789575377.383129'  # Three hours before HIGH, above the first committed cursor.


def month_html(*timestamps):
    rows = ''.join(
        '<div class="message" id="ts-' + ts + '"><span class="message-time" title="'
        + html.escape(json.dumps({'ts': ts, 'text': 'Synthetic civic update'}), quote=True)
        + '"></span></div>' for ts in timestamps)
    return ('<nav role="pagination"><a class="nav-link active" '
            'href="/index/channel/C/2026-09">2026-09</a>'
            '<a class="dropdown-item" href="/index/channel/C/2026-09">'
            f'2026-09<span class="badge">{len(timestamps)}</span></a></nav>'
            '<section role="feed">' + rows + '</section>')


def transport(monkeypatch, pages, *, limit):
    session = Mock(headers={})
    session.get.side_effect = [
        Mock(content=b'{}', json=lambda rows=rows: {'messages': rows})
        if isinstance(rows, list) else Mock(content=rows.encode(), text=rows)
        for rows in pages]
    budget = BudgetSession(session, Metrics(), limit=limit, interval=0)
    monkeypatch.setattr(inc.api, '_get', lambda client, url, **params: client.get(url, params=params))
    return session, budget


def test_one_page_resume_can_prove_complete_without_reloading_newer_rows(monkeypatch):
    _, first = transport(monkeypatch, [[{'ts': NEW}, {'ts': OLD}]], limit=1)
    saved, complete, _, cursor = inc.scan(first, 'C', LOWER, max_pages=1)
    assert not complete and cursor == OLD
    assert {row['ts'] for row in saved} == {NEW, OLD}

    # The newer row was durably observed in the prior scan, not this response.
    session, second = transport(monkeypatch, [[{'ts': OLD}], month_html(NEW, OLD)], limit=2)
    rows, complete, error, cursor = inc.scan(second, 'C', LOWER, max_pages=1, start_before=cursor)
    assert complete and not error and cursor is None
    assert {row['ts'] for row in rows} == {OLD}
    assert session.get.call_count == 2


def test_resume_proof_rejects_an_unseen_older_row_and_retains_cursor(monkeypatch):
    missing = '1789571777.100001'
    _, budget = transport(monkeypatch, [[{'ts': OLD}], month_html(NEW, OLD, missing)], limit=2)
    _, complete, error, cursor = inc.scan(budget, 'C', LOWER, max_pages=1, start_before=OLD)
    assert not complete and 'did not advance' in error
    assert cursor == OLD


def test_resume_html_still_requires_all_older_rows_seen_in_this_scan(monkeypatch):
    middle = '1789571777.100001'
    older = '1789571776.100001'
    _, budget = transport(monkeypatch, [
        [{'ts': middle}], [{'ts': middle}], month_html(NEW, OLD, middle, older)], limit=3)
    rows, complete, error, cursor = inc.scan(budget, 'C', LOWER, start_before=OLD)
    assert {row['ts'] for row in rows} == {middle}
    assert not complete and error and cursor == middle


def test_resume_budget_failure_preserves_previous_coverage(monkeypatch):
    session, budget = transport(monkeypatch, [[{'ts': OLD}]], limit=1)
    _, complete, error, cursor = inc.scan(budget, 'C', LOWER, max_pages=1, start_before=OLD)
    assert not complete and 'budget exhausted' in error and cursor == OLD
    assert session.get.call_count == 1


def test_resume_empty_filtered_page_preserves_cursor(monkeypatch):
    _, budget = transport(monkeypatch, [[]], limit=1)
    rows, complete, error, cursor = inc.scan(budget, 'C', LOWER, start_before=OLD)
    assert rows == [] and not complete and 'ambiguous empty page' in error
    assert cursor == OLD


def test_resume_proof_does_not_cross_months_or_accept_a_lower_coverage_boundary(monkeypatch):
    _, budget = transport(monkeypatch, [[{'ts': OLD}], month_html(NEW, OLD)], limit=2)
    assert not inc.scan(budget, 'C', Decimal('1788000000'), start_before=OLD)[1]
    assert not inc.api.channel_window_is_complete(
        Mock(), 'C', LOWER, {}, covered_after=LOWER - 1)


def test_persisted_single_page_scan_converges_next_run(tmp_path, monkeypatch):
    now = 1789600000
    monkeypatch.setattr(inc.time, 'time', lambda: now)
    channel = inc.api.ChannelRow('C', 'synthetic', '', '', 10, 2,
                                datetime.fromtimestamp(float(NEW), timezone.utc))
    monkeypatch.setattr(inc.api, 'fetch_channels', lambda _: [channel])
    _, budget = transport(monkeypatch, [[{'ts': NEW, 'text': 'Synthetic civic update'},
                                       {'ts': OLD, 'text': 'Earlier synthetic update'}]], limit=1)
    with Store(tmp_path / 'db') as store:
        inc.collect(store, session=budget)
        pending = read_state(store, 'slack:C')
        assert pending['pending_before'] == OLD and pending['pending_high'] == NEW
        assert 'last_complete_ts' not in pending
        assert not read_state(store, 'slack:health')['healthy']
        assert read_state(store, 'slack:health')['catch_up'] == {
            'resumed_channels': 0, 'cursor_progressed_channels': 1,
            'completed_channels': 0, 'pending_channels': 1}
        assert store.event_count() == 2

        now += 3600
        _, budget = transport(monkeypatch, [[{'ts': OLD, 'text': 'Earlier synthetic update'}],
                                           month_html(NEW, OLD)], limit=2)
        inc.collect(store, session=budget)
        finished = read_state(store, 'slack:C')
        assert finished['last_complete_ts'] == NEW
        assert finished['pending_before'] is None and not finished['gap']
        assert finished['last_success'] == now
        assert store.event_count() == 2
        assert read_state(store, 'slack:health')['healthy']
        assert read_state(store, 'slack:health')['catch_up'] == {
            'resumed_channels': 1, 'cursor_progressed_channels': 0,
            'completed_channels': 1, 'pending_channels': 0}


@pytest.mark.parametrize('failure', [RuntimeError, BudgetExceeded])
@pytest.mark.parametrize('resuming', [False, True])
def test_failed_snapshot_commit_cannot_advance_durable_coverage(tmp_path, monkeypatch, failure, resuming):
    now = 1789600000
    monkeypatch.setattr(inc.time, 'time', lambda: now)
    channel = inc.api.ChannelRow('C', 'synthetic', '', '', 10, 2,
                                datetime.fromtimestamp(float(NEW), timezone.utc))
    monkeypatch.setattr(inc.api, 'fetch_channels', lambda _: [channel])
    monkeypatch.setattr(inc, 'persist', Mock(side_effect=failure('Synthetic snapshot failure')))
    _, budget = transport(monkeypatch, [[{'ts': '1789400000'}]], limit=1)
    previous = {'last_complete_ts': str(LOWER), 'last_success': 123}
    if resuming:
        previous.update(pending_before=OLD, pending_lower=str(LOWER), pending_high=NEW)
    with Store(tmp_path / 'db') as store:
        with store.conn:
            write_state(store, 'slack:C', previous)
        inc.collect(store, session=budget)
        saved = read_state(store, 'slack:C')
        assert saved['last_complete_ts'] == previous['last_complete_ts']
        assert saved['last_success'] == 123
        for key in ('pending_before', 'pending_lower', 'pending_high'):
            assert saved.get(key) == previous.get(key)
        assert saved['gap'] and 'Synthetic snapshot failure' in saved['error']
        assert not read_state(store, 'slack:health')['healthy']
        assert read_state(store, 'slack:health')['catch_up']['completed_channels'] == 0


def test_partial_event_transaction_rolls_back_before_error_state_is_saved(tmp_path, monkeypatch):
    from rep0rter.collectors import state
    now = 1789600000
    monkeypatch.setattr(inc.time, 'time', lambda: now)
    channel = inc.api.ChannelRow('C', 'synthetic', '', '', 10, 2,
                                datetime.fromtimestamp(float(NEW), timezone.utc))
    monkeypatch.setattr(inc.api, 'fetch_channels', lambda _: [channel])
    original_write = state.write_state

    def fail_after_events(store, key, candidate):
        assert store.conn.in_transaction
        assert store.event_count() == 1
        assert candidate['last_complete_ts'] == NEW
        raise RuntimeError('Synthetic failure between events and cursor')

    monkeypatch.setattr(state, 'write_state', fail_after_events)
    _, budget = transport(monkeypatch, [[{'ts': NEW, 'text': 'Synthetic civic update'},
                                       {'ts': '1789400000'}]], limit=1)
    with Store(tmp_path / 'db') as store:
        with store.conn:
            original_write(store, 'slack:C', {'last_complete_ts': str(LOWER), 'last_success': 123})
        inc.collect(store, session=budget)
        saved = read_state(store, 'slack:C')
        assert store.event_count() == 0
        assert saved['last_complete_ts'] == str(LOWER) and saved['last_success'] == 123
        assert saved['gap'] and not saved.get('pending_before')
        assert not read_state(store, 'slack:health')['healthy']


def test_uncertain_durable_checkpoint_aborts_without_recoverable_error_state(tmp_path, monkeypatch):
    from rep0rter.runtime import DurabilityError
    now = 1789600000
    monkeypatch.setattr(inc.time, 'time', lambda: now)
    channel = inc.api.ChannelRow('C', 'synthetic', '', '', 10, 2,
                                datetime.fromtimestamp(float(NEW), timezone.utc))
    monkeypatch.setattr(inc.api, 'fetch_channels', lambda _: [channel])
    monkeypatch.setattr(inc, 'persist', Mock(side_effect=DurabilityError('Synthetic uncertain checkpoint')))
    _, budget = transport(monkeypatch, [[{'ts': NEW}, {'ts': '1789400000'}]], limit=1)
    with Store(tmp_path / 'db') as store:
        with store.conn:
            write_state(store, 'slack:C', {'last_complete_ts': str(LOWER)})
        with pytest.raises(DurabilityError):
            inc.collect(store, session=budget)
        assert read_state(store, 'slack:C') == {'last_complete_ts': str(LOWER)}
        assert read_state(store, 'slack:health') == {}


@pytest.fixture
def catch_up(tmp_path, monkeypatch):
    now = 1789586500
    channel = inc.api.ChannelRow('C', 'synthetic', '', '', 10, 2,
                                datetime.fromtimestamp(float(HIGH), timezone.utc))
    monkeypatch.setattr(inc.time, 'time', lambda: now)
    monkeypatch.setattr(inc.api, 'fetch_channels', lambda _: [channel])

    def run(*pages, count, elapsed=60):
        nonlocal now
        now += elapsed
        channel.total_messages = count
        session, budget = transport(monkeypatch, pages, limit=len(pages))
        with Store(tmp_path / 'db') as store:
            inc.collect(store, session=budget)
            state = read_state(store, 'slack:C')
            health = read_state(store, 'slack:health')
        assert session.get.call_count == len(pages)
        return session.get.call_args_list[0].kwargs['params'], state, health

    return run


def messages(*timestamps):
    return [{'ts': ts, 'text': 'Synthetic civic update'} for ts in timestamps]


@pytest.mark.parametrize('head, reason', [
    ([], 'budget exhausted'),
    ([[{'ts': HIGH, 'channel': 'OTHER'}]], 'cannot verify archive channel'),
])
def test_empty_after_retry_keeps_inclusive_lower_until_head_is_read(tmp_path, catch_up, head, reason):
    # HIGH is a filtered join. Strict after excludes the other row at the
    # exact lower second. The first run cannot verify the unbounded head.
    params, first, health = catch_up([], *head, count=2, elapsed=0)
    assert reason in first['error'] and not health['healthy']
    edge = params['after'] + '.000000'
    retry, state, health = catch_up([], messages(edge), count=2, elapsed=3600)
    with Store(tmp_path / 'db') as store:
        assert store.get_event('slack:C:' + edge)
    assert retry == params and state['last_complete_ts'] == edge
    assert health['history_complete'] and health['healthy']
    assert 'pending_window_lower' not in state and not state.get('pending_lower')


@pytest.mark.parametrize('days', [2, 7])
def test_directory_uses_last_request_before_channel_scan(tmp_path, monkeypatch, days):
    now = 1789586500
    posted = now if days == 2 else now - 4 * 86400
    channel = inc.api.ChannelRow('C', 'synthetic', '', '', 10, 2,
                                 datetime.fromtimestamp(posted, timezone.utc))
    monkeypatch.setattr(inc.time, 'time', lambda: now)

    def directory(client):
        client.get('directory')
        return [channel]

    monkeypatch.setattr(inc.api, 'fetch_channels', directory)
    lower = str(now - days * 86400)
    edge = lower + '.000001'
    with Store(tmp_path / 'db') as store:
        _, budget = transport(monkeypatch, [[]], limit=1)
        inc.collect(store, session=budget)
        deferred = read_state(store, 'slack:C')
        assert deferred['gap'] and 'last_attempt' not in deferred and 'last_refresh' not in deferred
        assert not read_state(store, 'slack:health')['history_complete']
        now += 3600
        session, budget = transport(monkeypatch, [[], messages(edge), messages(lower + '.000000')], limit=3)
        inc.collect(store, session=budget)
        assert session.get.call_args_list[1].kwargs['params']['after'] == lower
        assert store.get_event('slack:C:' + edge)
        assert read_state(store, 'slack:health')['history_complete']
        assert 'pending_window_lower' not in read_state(store, 'slack:C')


@pytest.mark.parametrize('legacy_change', [False, True])
def test_late_arrival_above_resumed_cursor_is_stored_before_healthy(tmp_path, catch_up, legacy_change):
    _, first, _ = catch_up(messages(HIGH, OLD), count=2)
    assert first['pending_before'] == OLD
    if legacy_change:
        # Older collectors recorded the changed count but no recheck bound.
        with Store(tmp_path / 'db') as store, store.conn:
            write_state(store, 'slack:C', dict(first, total_messages=3, head_changed=True))
    params, resumed, health = catch_up(messages(OLD), month_html(HIGH, LATE, OLD), count=3)
    assert params['before'] == '1789571778'
    assert resumed['error'] == inc.HEAD_PENDING and not health['history_complete']
    with Store(tmp_path / 'db') as store:
        assert store.get_event('slack:C:' + LATE) is None

    params, final, health = catch_up(messages(HIGH, LATE, OLD), count=3)
    with Store(tmp_path / 'db') as store:
        assert {r[0] for r in store.conn.execute('SELECT id FROM events')} == {
            'slack:C:' + ts for ts in (HIGH, LATE, OLD)}
    assert params['after'] == '1789571777'
    assert final['last_complete_ts'] == HIGH and not final['gap']
    assert health['healthy'] and health['history_complete']
    assert health['catch_up']['pending_channels'] == 0


def test_busy_rechecks_advance_and_return_to_normal_overlap(tmp_path, catch_up):
    earlier = '1789560000.000001'
    normal = str(Decimal(HIGH) - inc.OVERLAP)
    catch_up(messages(HIGH, normal, OLD), count=5)
    params, state, _ = catch_up(messages(OLD, earlier), count=6)
    assert params['before'] == '1789571778' and state['pending_before'] == earlier
    params, state, _ = catch_up(messages(earlier, '1789300000'), count=7)
    assert params['before'] == '1789560001' and state['error'] == inc.HEAD_PENDING

    # Both the original scan and the recheck span multiple runs. Every run
    # changes the directory, but only one pass needs the extended interval.
    head = '1789586501.000001'
    params, state, health = catch_up(messages(head, HIGH, normal, LATE, OLD), count=8)
    assert params['after'] == '1789560000'
    assert state['pending_lower'] == earlier and state['pending_before'] == OLD
    assert not health['history_complete']
    params, state, health = catch_up(messages(OLD, earlier), count=9)
    assert params['before'] == '1789571778'
    assert state['last_complete_ts'] == head and state['error'] == inc.HEAD_PENDING
    assert not health['history_complete']

    # Cover a new arrival inside the recheck's own overlap, even though the
    # newer high-water mark would now miss it. Leave the older history behind.
    recent = '1789579000.000001'
    params, state, health = catch_up(messages(head, HIGH, recent, normal), count=10)
    assert params['after'] == '1789578977' and health['history_complete']
    assert not state['pending_before'] and not state.get('head_changed')
    with Store(tmp_path / 'db') as store:
        assert store.get_event('slack:C:' + LATE)
        assert store.get_event('slack:C:' + recent)
    params, _, health = catch_up(messages(head, HIGH), messages(HIGH, recent), count=11)
    assert params['after'] == str(int(Decimal(head)) - inc.OVERLAP) and health['healthy']


def test_recheck_survives_budget_and_rollback_and_respects_exclusions(tmp_path, catch_up, monkeypatch):
    from rep0rter import policy
    from rep0rter.collectors import state

    catch_up(messages(HIGH, OLD), count=2)
    catch_up(messages(OLD), month_html(HIGH, LATE, OLD), count=3)
    params, pending, health = catch_up([], count=3)
    assert 'budget exhausted' in pending['error'] and not health['history_complete']
    assert params['after'] == '1789571777'
    excluded = '1789575378.000001'
    with Store(tmp_path / 'db') as store:
        policy.add_rule(store, 'event', 'slack:C:' + excluded)

    def fail_after_events(store, key, candidate):
        assert store.conn.in_transaction and store.get_event('slack:C:' + LATE)
        raise RuntimeError('synthetic rollback')

    page = messages(HIGH, excluded, LATE, OLD)
    with monkeypatch.context() as patch:
        patch.setattr(state, 'write_state', fail_after_events)
        _, failed, health = catch_up(page, count=4)
    assert failed['error'] == 'synthetic rollback' and not health['history_complete']
    with Store(tmp_path / 'db') as store:
        assert store.get_event('slack:C:' + LATE) is None
    params, _, health = catch_up(page, count=4, elapsed=3600)
    assert params['after'] == '1789571777' and health['history_complete']
    with Store(tmp_path / 'db') as store:
        assert store.get_event('slack:C:' + LATE)
        assert not store.get_event('slack:C:' + excluded)
