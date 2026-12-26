"""RSS names shown by the reader must not expose mailbox placeholders."""
from dataclasses import replace

import pytest
from bs4 import BeautifulSoup

from rep0rter import stories
from rep0rter.publishers import site
from rep0rter.store import Container, Event, Post
from test_site import published_site  # noqa: F401
from test_stories import NOW, candidates, feed_event, publish


@pytest.mark.parametrize('author,expected', [
    ('noreply@example.test (Civic Lab)', 'Civic Lab'),
    ('Ada Lin <ada@example.test>', 'Ada Lin'),
    ('noreply@example.test', 'Community Journal'),
    ('noreply @ example.test', 'Community Journal'),
    ('no-reply @ example.test (Civic Lab)', 'Civic Lab'),
    ('Home', 'Community Journal'),
    ('noreply@example.test (Home)', 'Community Journal'),
    ('Community writers', 'Community writers'),
    ('City Lab @ Taipei', 'City Lab @ Taipei'),
])
def test_rss_author_display_preserves_filter_identity_and_source(published_site, author, expected):
    store, cfg, *_ = published_site
    feed = Container('rss:example', 'rss', 'Community Journal')
    event = Event('rss:item', 'rss', 'article', feed.id, 1700000555, author_name=author,
                  meta={'visibility': 'public'}, text='Civic news', url='https://example.test/item')
    store.upsert_container(feed)
    store.upsert_events([event])
    store.add_post(Post(event.id, 1700000600, 8, 'New map', 'A local map was released'))
    original_key = site._filter_metadata(event, feed)['filter_author']
    if author == 'noreply@example.test (Civic Lab)':
        assert original_key == '27b40fad9ee4c77f7232'
    site.build(store, cfg)
    doc = BeautifulSoup((cfg.site_dir / 'index.html').read_text(), 'html.parser')
    card = doc.select_one('article[data-author="' + original_key + '"]')
    assert card['data-author-label'] == expected
    assert card.select_one('.byline').get_text().endswith(expected)
    assert '@example.test' not in str(card)
    assert '@example.test' not in (cfg.site_dir / 'feed.xml').read_text()
    assert store.get_event(event.id).author_name == author


def test_feed_name_fallback_also_distinguishes_names_from_mailboxes():
    from rep0rter.sources import rss_byline
    assert rss_byline('Home', Container('id', 'rss', 'City Lab @ Taipei')) == 'City Lab @ Taipei'
    assert rss_byline('Home', Container('id', 'rss', 'editor @ example.test')) == 'RSS'


def test_multiple_feed_sources_show_names_on_story_page(published_site):
    store, cfg, *_ = published_site
    first = replace(feed_event('rss:first', 'https://example.test/item?utm_source=feed'),
                    author_name='noreply@example.test (Civic Lab)')
    second = replace(feed_event('rss:second', 'https://example.test/item'),
                     author_name='noreply@example.test')
    store.upsert_container(Container(second.container_id, 'rss', 'Second Journal'))
    store.upsert_events([first, second])
    candidate, = stories.expand_candidates(store, cfg, candidates(first, second), NOW)
    post = publish(cfg, store, candidate)
    site.build(store, cfg)
    doc = BeautifulSoup((cfg.site_dir / f'posts/{post.id}/index.html').read_text(), 'html.parser')
    assert {a.text for a in doc.select('.story-history a')} == {'Civic Lab', 'Second Journal'}
