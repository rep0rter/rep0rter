"""Scope for new automatic reporting. Never use this as a withdrawal policy."""

import os

# These source identities inform ranking only. They never enable collection.
TAIWAN_FEEDS = (
    'https://ocf.tw/feed.xml',
    'https://blog.ocf.tw/feeds/posts/default?alt=rss',
)
# The public g0v directory includes this cross-workspace bridge. Use its
# stable ID so a rename cannot silently resume collection.
FTO_CHANNEL = 'C01Q8THBQG6'


def configured_feeds():
    urls = (item.strip() for key in ('REP0RTER_FEEDS', 'REP0RTER_RSS_FEEDS')
            for item in os.getenv(key, '').split(','))
    return list(dict.fromkeys(url for url in urls if url))


def cfj_slack_enabled():
    """Require both settings for collection and for previously cached messages."""
    from .collectors.cfj_slack import is_archive_url
    return (os.getenv('REP0RTER_CFJ_SLACK_ENABLED') == '1'
            and any(is_archive_url(url) for url in configured_feeds()))


def taiwan_source(event):
    """Prioritize by community of origin, never by language or author identity."""
    cid = event.container_id
    if cid.startswith('slack:'):
        return not cid.startswith('slack:cfj:') and cid != 'slack:' + FTO_CHANNEL
    if cid.startswith('rss-feed:'):
        return cid.removeprefix('rss-feed:') in TAIWAN_FEEDS
    return cid.startswith(('github:g0v/', 'github:ocftw/', 'github:cofacts/'))


def _in_scope(container_id):
    if container_id == 'slack:' + FTO_CHANNEL:
        return False
    return not container_id.startswith('slack:cfj:') or cfj_slack_enabled()


def in_scope(event):
    """Apply chat boundaries to cached material without withdrawing old posts."""
    return _in_scope(event.container_id) and all(
        isinstance(ref, dict) and _in_scope(ref.get('container_id') or '')
        for ref in event.meta.get('references', [])
    )
