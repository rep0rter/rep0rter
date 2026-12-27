"""The Taiwan default must work on an upgrade with old settings and old rows."""
from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from dotenv import dotenv_values

from rep0rter import cli, reporter
from rep0rter.collectors import registry, slack_incremental
from rep0rter.collectors.state import read_state, write_state
from rep0rter.config import Config
from rep0rter.coverage import FTO_CHANNEL, TAIWAN_FEEDS, in_scope, taiwan_source
from rep0rter.store import Event, Post, Store

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = 'slack:' + FTO_CHANNEL
NOW = 1798355256
TEXT = '公民科技工作坊招募志工，開放報名，歡迎一起探索開放資料並且參與社群協作 https://example.org/join'


def test_sample_includes_international_public_feeds_but_not_chat():
    example = dotenv_values(ROOT / '.env.example')
    assert example['REP0RTER_CFJ_SLACK_ENABLED'] == '0'
    feeds = example['REP0RTER_FEEDS'].split(',')
    assert feeds[:2] == list(TAIWAN_FEEDS)
    assert 'https://codefor.kr/boards/news.xml' in feeds
    assert 'https://www.code4japan.org/news' in feeds
    assert registry.cfj_slack.URL + '/' not in feeds
    catalog = json.loads((ROOT / 'rep0rter/feed_catalog.json').read_text())
    assert {row['url'] for row in catalog if row['status'] == 'active'} <= set(feeds)
    for workflow in ('report.yml', 'host-export.yml'):
        assert 'slack-archive-2fl' not in (ROOT / '.github/workflows' / workflow).read_text()


@pytest.mark.parametrize('flag', [None, '0', 'false', 'typo'])
def test_upgrade_preserves_overseas_sources_but_skips_chat(tmp_path, monkeypatch, flag):
    if flag is not None:
        monkeypatch.setenv('REP0RTER_CFJ_SLACK_ENABLED', flag)
    monkeypatch.setenv('REP0RTER_GITHUB_REPOS', 'codeforjapan/mapprint,Code-for-Korea/where-is-my-bus')
    notion = 'https://example.notion.site/Home-' + '9' * 32
    jp, kr = 'https://www.code4japan.org/news', 'https://codefor.kr/boards/news.xml'
    monkeypatch.setenv('REP0RTER_FEEDS', ','.join([TAIWAN_FEEDS[0], registry.cfj_slack.URL + '/', notion, jp]))
    monkeypatch.setenv('REP0RTER_RSS_FEEDS', ','.join([registry.cfj_slack.URL, kr, TAIWAN_FEEDS[0]]))
    for module in (registry.github, registry.rss, registry.notion, registry.cfj_slack, slack_incremental):
        monkeypatch.setattr(module, 'collect', Mock(return_value=0))
    with Store(tmp_path / 'db') as store:
        registry.collect_all(store, session=Mock(headers={}))
        health = json.loads(store.get_kv('collector_health'))
        assert set(health['sources']) == {'slack', 'rss', 'github', 'notion'}
        assert registry.rss.collect.call_args.args[1] == [TAIWAN_FEEDS[0], jp, kr]
        assert registry.notion.collect.call_args.args[1] == [notion]
        assert registry.github.collect.call_args.args[1] == ['codeforjapan/mapprint', 'Code-for-Korea/where-is-my-bus']
        registry.cfj_slack.collect.assert_not_called()


def test_skip_bridge_pages_even_with_pending_refresh_and_old_posts(tmp_path, monkeypatch):
    channel = slack_incremental.api.ChannelRow(FTO_CHANNEL, 'renamed', '', '', 10, 2, None)
    monkeypatch.setattr(slack_incremental.api, 'fetch_channels', lambda _: [channel])
    session = Mock(headers={})
    root = BRIDGE + ':1700000000.000001'
    with Store(tmp_path / 'db') as store:
        reply = Event(BRIDGE + ':1700000001.000001', 'slack', 'thread_reply', BRIDGE,
                      NOW, text=TEXT, parent_id=root)
        store.upsert_events([reply])
        with store.conn:
            write_state(store, 'slack:root_refresh', {root: {'error': 'missing root'}})
            write_state(store, BRIDGE, {'gap': True, 'error': 'pending'})
        assert slack_incremental.collect(store, session=session) == 0
        session.get.assert_not_called()
        assert read_state(store, 'slack:health')['healthy']
        assert store.get_event(reply.id).text == TEXT
        assert not in_scope(replace(reply, container_id='slack:C', parent_id=None,
                                    meta={'references': [{'container_id': BRIDGE, 'public': True}]}))


def test_existing_bridge_and_cfj_chat_cannot_trigger_writing_or_translation(tmp_path, monkeypatch):
    monkeypatch.setattr(reporter.time, 'time', lambda: NOW)
    cfg = Config(data_dir=tmp_path, score_threshold=0, ai_base_url='https://example.test', ai_api_key='fake')
    root = Event(BRIDGE + ':1', 'slack', 'message', BRIDGE, NOW-1, text=TEXT)
    reply = replace(root, id=BRIDGE + ':2', parent_id=root.id, kind='thread_reply', text='活動取消')
    cfj = replace(root, id='slack:cfj:C:3', container_id='slack:cfj:C')
    assert not in_scope(cfj)
    assert in_scope(replace(root, container_id='slack:C', text='한국어'))
    with Store(cfg.db_path) as store:
        store.upsert_events([root, reply, cfj])
        store.add_post(Post(root.id, NOW-1, 10, '舊報導', '保留原文'))
        write = Mock()
        monkeypatch.setattr(reporter, 'write', write)
        assert reporter.draft_posts(store, cfg, use_llm=False) == []
        write.assert_not_called()
        assert cli._backfill_translations(store, cfg)['attempted'] == 0
        assert store.recent_posts()[0][0].headline == '舊報導'
        assert store.event_count() == 3
        assert store.conn.execute('SELECT count(*) FROM editorial_decisions').fetchone()[0] == 0


@pytest.mark.parametrize('mode', ['shadow', 'active'])
def test_taiwan_first_after_threshold_without_discarding_foreign_news(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(reporter.time, 'time', lambda: NOW)
    cfg = Config(data_dir=tmp_path, editorial_mode=mode, max_items_per_run=1)
    local = Event('rss:local', 'rss', 'article', 'rss-feed:' + TAIWAN_FEEDS[0], NOW-100,
                  text='Open data workshop for civic tech teams in the community', url='https://ocf.tw/workshop',
                  meta={'visibility': 'public', 'eligible': True})
    overseas = replace(local, id='rss:overseas', container_id='rss-feed:https://codefor.kr/boards/news.xml',
                       ts=NOW, reaction_count=32, text=TEXT, url='https://codefor.kr/posts/123')
    weak = replace(local, id='rss:weak', text='hello')
    assert taiwan_source(local) and not taiwan_source(overseas)
    assert taiwan_source(replace(local, container_id='github:g0v/example'))
    assert not taiwan_source(replace(local, container_id='github:g0v-other/example'))
    with Store(cfg.db_path) as store:
        store.upsert_events([local, overseas, weak])
        picks = reporter.select_candidates(store, cfg, NOW, limit_all=True)
        assert [c.event.id for c in picks] == [local.id, overseas.id]
        assert picks[0].score < picks[1].score
        assert reporter.select_candidates(store, cfg, NOW)[0].event.id == local.id
        assert reporter._prioritize_writer_candidates(store, picks[::-1], NOW)[0].event.id == local.id
        store.add_post(Post(local.id, NOW, 6, '在地活動', '活動開放報名'))
        assert reporter.select_candidates(store, cfg, NOW)[0].event.id == overseas.id


def test_cached_chat_requires_both_settings(monkeypatch):
    event = Event('slack:cfj:C:1', 'slack', 'message', 'slack:cfj:C', NOW, text=TEXT)
    monkeypatch.setenv('REP0RTER_CFJ_SLACK_ENABLED', '1')
    assert not in_scope(event)
    monkeypatch.setenv('REP0RTER_RSS_FEEDS', registry.cfj_slack.URL + '/')
    assert in_scope(event)
    assert not taiwan_source(event)
    assert not in_scope(replace(event, container_id=BRIDGE))


def test_retired_chat_rows_do_not_consume_old_root_refresh_slots(tmp_path, monkeypatch):
    monkeypatch.setattr(slack_incremental.time, 'time', lambda: NOW)
    channel = slack_incremental.api.ChannelRow('C', 'community', '', '', 10, 1, None)
    monkeypatch.setattr(slack_incremental.api, 'fetch_channels', lambda _: [channel])
    refresh = Mock(return_value=None)
    monkeypatch.setattr(slack_incremental, 'refresh_root', refresh)
    with Store(tmp_path / 'db') as store:
        for index, cid in enumerate((BRIDGE, 'slack:cfj:OLD', 'slack:C')):
            store.upsert_events([Event(cid + ':1.000001', 'slack', 'message', cid, 1, text=TEXT)])
            with store.conn:
                store.conn.execute('UPDATE events SET last_seen=? WHERE container_id=?', (index, cid))
        slack_incremental.collect(store, max_channels=0, session=Mock(headers={}))
        assert refresh.call_count == 1
        assert refresh.call_args.args[1:3] == ('C', '1.000001')
