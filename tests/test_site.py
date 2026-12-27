"""Offline regressions for localized feeds, durable URLs, and generated assets."""

import hashlib
import io
import json
import re
import time
from dataclasses import replace
from datetime import datetime
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

import pytest
from bs4 import BeautifulSoup
from PIL import Image

from rep0rter.config import Config
from rep0rter.publishers import site
from rep0rter.store import Container, Event, Post, Store


EDITIONS = {
    "zh-TW": ("index.zh-TW.html", "feed.zh-TW.xml"),
    "ko": ("index.ko.html", "feed.ko.xml"),
    "ja": ("index.ja.html", "feed.ja.xml"),
    "en": ("index.html", "feed.xml"),
}


@pytest.fixture
def published_site(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, site_url="https://example.test/reporter")
    rendered_ids = []

    def render(renderer, event, container, names, *, theme="light"):
        rendered_ids.append(event.id)
        filename = hashlib.sha256(event.id.encode()).hexdigest() + ("-dark" if theme == "dark" else "") + ".png"
        path = renderer.cfg.site_dir / "cards" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (2, 2), "black" if theme == "dark" else "white").save(path)
        return path

    monkeypatch.setattr(site.CardRenderer, "render", render)
    def render_report(renderer, event, container, post, language, *, theme="light"):
        path = renderer.cfg.site_dir / 'cards' / f'report-{post.id}-{language}{"-dark" if theme == "dark" else ""}.png'
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (2, 2), 'navy' if theme == 'dark' else 'blue').save(path)
        return path
    monkeypatch.setattr(site.CardRenderer, "render_report", render_report)
    with Store(cfg.db_path) as store:
        container = Container(id="slack:C_TEST", source="slack", name="Original channel")
        store.upsert_container(container)
        entries = []
        for index in range(2):
            event = Event(
                id=f"slack:C_TEST:{1700000000 + index}", source="slack", kind="message",
                container_id=container.id, ts=1700000000 + index,
                author_name='Author <script>alert("author")</script>',
                text='Original <script>alert("text")</script> & story',
                url=f"https://source.example.test/messages/{index}",
            )
            store.upsert_events([event])
            translations = {
                language: {
                    "headline": f'{language}: <img src=x onerror="alert(1)"> & title {index}',
                    "summary": f'{language}: <script>alert("summary")</script> & summary {index}',
                }
                for language in EDITIONS
            }
            post = Post(
                event_id=event.id, published_at=1700000100 + index, score=10,
                headline=f"Saved title {index}", summary=f"Saved summary {index}",
                translations=translations,
            )
            post.id = store.add_post(post)
            entries.append((post, event))
        site.build(store, cfg, limit=1)
        yield store, cfg, container, entries, rendered_ids


def html(path):
    return BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")


def test_reader_query_serves_the_requested_html_before_scripts_run(published_site):
    from rep0rter.web import create_app
    _, cfg, _, entries, _ = published_site
    client = create_app(cfg).test_client()
    for code, language in [('ZH', 'zh-TW'), ('zh-TW', 'zh-TW'), ('JA', 'ja'), ('ko', 'ko'), ('EN', 'en')]:
        for prefix in ('', f'posts/{entries[-1][0].id}/'):
            expected = (cfg.site_dir / prefix / EDITIONS[language][0]).read_bytes()
            for name in (['index.html'] if prefix else ['', 'index.html']):
                response = client.get(f'/{prefix}{name}?q=hello&lang={code}')
                assert response.status_code == 200 and response.data == expected
                assert BeautifulSoup(response.data, 'html.parser').html['lang'] == language
    for path in ('/index.html?lang=unknown', '/index.ja.html?lang=ZH', '/feed.xml?lang=KO'):
        assert client.get(path).data == (cfg.site_dir / path[1:].split('?')[0]).read_bytes()
    assert client.get('/posts/123456/index.html?lang=ZH').status_code == 404


def local_path(cfg, url):
    """Resolve like a static web server: URL escapes are decoded before lookup."""
    base = urlsplit(cfg.site_url.rstrip("/") + "/")
    parsed = urlsplit(url)
    assert parsed.netloc == base.netloc
    assert parsed.path.startswith(base.path)
    relative = unquote(parsed.path[len(base.path):])
    return cfg.site_dir / (relative.rstrip('/') + '.html' if relative in ('ppt', 'ppt/') else relative)


def test_author_avatar_publishes_one_local_asset_for_shared_photo(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), "teal").save(buffer, format="PNG")
    photo = buffer.getvalue()
    monkeypatch.setattr(site, "identity_image", lambda event, config: photo)
    event = Event("slack:C:1", "slack", "message", "slack:C", 1,
                  meta={"avatar_url": "https://identity.example.test/person.png"})

    asset = site._author_avatar(event, cfg)
    shared_asset = site._author_avatar(replace(event, id="slack:C:2"), cfg)

    assert shared_asset == asset
    assert asset.startswith("cards/avatar-")
    assert (cfg.site_dir / asset).read_bytes() == photo
    assert len(list((cfg.site_dir / "cards").glob("avatar-*.png"))) == 1


def test_author_avatar_without_identity_does_not_fetch_or_publish(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    calls = []
    monkeypatch.setattr(site, "identity_image", lambda event, config: calls.append(event.id))
    event = Event("slack:C:1", "slack", "message", "slack:C", 1)

    assert site._author_avatar(event, cfg) == ""
    assert calls == []
    unavailable = replace(event, meta={"avatar_url": "https://identity.example.test/gone.png"})
    assert site._author_avatar(unavailable, cfg) == ""
    assert calls == [event.id]
    assert not (cfg.site_dir / "cards").exists()


def test_author_byline_preserves_local_photo_and_initial_fallback_across_editions(published_site, monkeypatch):
    store, cfg, _, entries, _ = published_site
    with_photo, without_photo = entries[-1], entries[0]
    photo_event = replace(with_photo[1], meta={"avatar_url": "https://identity.example.test/person.png"})
    store.upsert_events([photo_event])
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), "teal").save(buffer, format="PNG")
    photo = buffer.getvalue()
    monkeypatch.setattr(site, "identity_image", lambda event, config: photo)

    for _ in range(2):
        site.build(store, cfg)
        # Asset cleanup and subsequent atomic releases must retain byline media.
        assets = list((cfg.site_dir / "cards").glob("avatar-*.png"))
        assert len(assets) == 1
        assert assets[0].read_bytes() == photo
        for _, (page, _) in EDITIONS.items():
            paths = [cfg.site_dir / page,
                     cfg.site_dir / "posts" / str(with_photo[0].id) / page]
            for path in paths:
                article = html(path).find("article", id=str(with_photo[0].id))
                avatar = article.select_one(".byline [data-author-avatar]")
                assert avatar is not None
                assert avatar["alt"] == ""
                assert avatar.parent["aria-hidden"] == "true"
                assert avatar["width"] == avatar["height"] == "29"
                assert not urlsplit(avatar["src"]).netloc
                assert (path.parent / avatar["src"]).resolve() == assets[0].resolve()
                assert article.select_one(".byline").get_text().count(photo_event.author_name) == 1
                assert "identity.example.test" not in str(article)
            fallback_path = cfg.site_dir / "posts" / str(without_photo[0].id) / page
            fallback = html(fallback_path).select_one(".byline .avatar-initial")
            assert not fallback.select("img")
            assert fallback.get_text() == without_photo[1].author_name[0]


def test_four_editions_escape_content_and_preserve_legacy_feed_guids(published_site):
    from rep0rter.i18n import COPY
    _, cfg, _, entries, rendered_ids = published_site
    latest, latest_event = entries[-1]
    assert set(rendered_ids) == {event.id for _, event in entries}
    for language, (page, feed) in EDITIONS.items():
        doc = html(cfg.site_dir / page)
        assert doc.html["lang"] == language
        assert doc.select_one("h3").get_text() == latest.translations[language]["headline"]
        assert doc.select_one("p.summary").get_text() == latest.translations[language]["summary"]
        assert len(doc.select("article")) == 1
        assert not doc.select("article details.original-source, article blockquote")
        assert latest_event.text not in doc.select_one("article").get_text()
        assert doc.select_one(f'article .meta a[href="{latest_event.url}"]')
        assert not doc.select("article script, article img[onerror]")
        # The feed article is the only place a story appears; no duplicate highlight card.
        assert not doc.select('[data-preview-post-id]')
        assert doc.h1.get_text() == COPY[language]['title']
        links = doc.select(".masthead-actions a[data-language]")
        assert {link['data-language'] for link in links} == set(EDITIONS)
        assert doc.select_one('.language-menu [aria-current=page]')['data-language'] == language

        tree = ElementTree.parse(cfg.site_dir / feed)
        assert tree.findtext("channel/language") == language
        items = tree.findall("channel/item")
        assert len(items) == 1
        item = items[0]
        assert item.findtext("title") == latest.translations[language]["headline"]
        assert latest.translations[language]["summary"] in item.findtext("description")
        # Deployed readers know numeric GUIDs; fixing Event.id must not replay old stories.
        assert item.findtext("guid") == str(latest.id)
        assert item.find("guid").get("isPermaLink") == "false"
        assert item.findtext("guid") != latest_event.id
        assert local_path(cfg, item.findtext("link")).is_file()
        enclosure = item.find("enclosure")
        assert enclosure.get("type") == "image/png"
        assert local_path(cfg, enclosure.get("url")).stat().st_size == int(enclosure.get("length"))


def test_older_stories_keep_permanent_pages_outside_homepage_window(published_site):
    _, cfg, _, entries, _ = published_site
    oldest, original = entries[0]
    for language, (page, _) in EDITIONS.items():
        assert not html(cfg.site_dir / page).find("article", id=str(oldest.id))
        permanent = cfg.site_dir / "posts" / str(oldest.id) / page
        doc = html(permanent)
        assert doc.select_one("article")["id"] == str(oldest.id)
        assert not doc.select("article details.original-source, article blockquote")
        assert original.text not in doc.select_one("article").get_text()
        assert doc.select_one(f'article .meta a[href="{original.url}"]')
        assert doc.select_one('meta[property="og:type"]')["content"] == "article"


def test_home_feed_shows_latest_localized_stories_first_without_duplicate_highlights(published_site):
    store, cfg, _, entries, _ = published_site
    for index in range(3):
        event = replace(entries[-1][1], id=f'latest-preview:{index}', ts=1700001000 + index,
                        url=f'https://source.example.test/latest/{index}')
        store.upsert_events([event])
        translations = {
            language: {'headline': f'{language}: 最新消息 {index}', 'summary': f'{language}: 重點摘要 {index}'}
            for language in EDITIONS
        }
        post = Post(event_id=event.id, published_at=1700002000 + index, score=10,
                    headline=f'Latest {index}', summary=f'Summary {index}', translations=translations)
        post.id = store.add_post(post)
        entries.append((post, event))
    site.build(store, cfg)
    expected = list(reversed(entries))[:3]
    for language, (page, _) in EDITIONS.items():
        doc = html(cfg.site_dir / page)
        # Each story appears once, in the feed: no highlight card repeats headlines.
        assert not doc.select('[data-preview-post-id], .hero-latest, .glass-scene')
        articles = doc.select('.story-days article')
        for node, (post, _) in zip(articles, expected):
            assert node['id'] == str(post.id)
            assert post.translations[language]['headline'] in node.get_text()
            assert post.translations[language]['summary'] in node.get_text()
            assert node.select_one(f'a[href="posts/{post.id}/{page}"]')
            assert node.select_one('time')
            assert '#Original channel' in node.get_text()
            assert not node.select('script, img[onerror]')
        assert len(articles) == len(entries)
        assert [node['id'] for node in articles] == [str(post.id) for post, _ in reversed(entries)]
        assert doc.text.count(expected[0][0].translations[language]['headline']) == 1
        ids = [node['id'] for node in doc.select('[id]')]
        assert len(ids) == len(set(ids))
        for path in (cfg.site_dir / 'posts' / str(expected[0][0].id) / page,
                     local_path(cfg, urljoin(cfg.site_url + '/', doc.select_one('a.channel')['href']))):
            assert not html(path).select('[data-preview-post-id]')


def test_english_default_and_existing_explicit_english_links(published_site):
    _, cfg, _, entries, _ = published_site
    doc = html(cfg.site_dir / "index.html")
    assert doc.html["lang"] == "en"
    links = doc.select("a[data-language]")
    assert len(links) == 4
    chinese = next(link for link in links if link['data-language'] == 'zh-TW')
    assert chinese['data-language'] == 'zh-TW'
    assert chinese["href"] == "index.zh-TW.html"
    assert html(cfg.site_dir / chinese["href"]).html["lang"] == "zh-TW"
    # Existing feed subscriptions, bookmarks, and links to source/history pages
    # stay valid; aliases advertise the canonical English URL.
    for canonical in cfg.site_dir.rglob("index.html"):
        alias = canonical.with_name("index.en.html")
        assert alias.read_bytes() == canonical.read_bytes()
        expected = cfg.site_url + "/" + canonical.relative_to(cfg.site_dir).as_posix()
        assert html(alias).select_one('link[rel="canonical"]')["href"] == expected
    assert (cfg.site_dir / "feed.en.xml").read_bytes() == (cfg.site_dir / "feed.xml").read_bytes()
    for filename in ("feed.xml", "feed.en.xml", "feed.zh-TW.xml"):
        assert ElementTree.parse(cfg.site_dir / filename).findtext("channel/item/guid") == str(entries[-1][0].id)


def test_explicit_english_link_overrides_stored_language_without_redirect(published_site):
    # Execute the actual served script against a minimal DOM; a stored choice
    # must never take over an explicitly requested English URL.
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("Node.js required to execute the language navigation script")
    _, cfg, _, _, _ = published_site
    script = """
const assert = require('node:assert/strict');
global.document = {
  documentElement: {lang: 'en'}, readyState: 'complete',
  addEventListener: () => {}, querySelectorAll: () => [],
};
global.location = new URL('https://example.test/?lang=EN');
location.replace = () => assert.fail('unexpected redirect');
global.window = {addEventListener: () => {}, history: {state: null,
  replaceState(state, title, url) {
    assert.equal(new URL(url).searchParams.get('lang'), 'EN');
    location.href = String(url);
  }
}};
global.fetch = () => assert.fail('old stored preference must not fetch another edition');
global.localStorage = {getItem: () => 'zh-TW'};
""" + (cfg.site_dir / "language.js").read_text()
    subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)


def test_english_report_cards_and_feed_images_stay_localized(published_site):
    _, cfg, _, entries, _ = published_site
    latest = entries[-1][0]
    for page in (cfg.site_dir / 'index.html', cfg.site_dir / f'posts/{latest.id}/index.html'):
        doc = html(page)
        article = doc.find('article', id=str(latest.id))
        report = article.select_one('figure img')
        assert report['src'].endswith(f'cards/report-{latest.id}-en.png')
        assert report['alt'].startswith('English report card.')
        assert len(article.select('figure img')) == 1
        if 'posts' in str(page):
            # Feed thumbnails are captionless; the story page names the report card once.
            assert 'Summary by rep0rter' in article.select_one('figcaption').get_text()
            assert doc.select_one('meta[property="og:image"]')['content'].endswith(report['src'].removeprefix('../../'))
    english_image = ElementTree.parse(cfg.site_dir / 'feed.xml').find('channel/item/enclosure').get('url')
    chinese_image = ElementTree.parse(cfg.site_dir / 'feed.zh-TW.xml').find('channel/item/enclosure').get('url')
    assert english_image != chinese_image
    assert english_image.endswith(f'cards/report-{latest.id}-en.png')


def test_missing_english_translation_uses_honest_pending_copy_without_saving_it(published_site, monkeypatch):
    store, cfg, _, entries, _ = published_site
    latest = entries[-1][0]
    translations = {key: value for key, value in latest.translations.items() if key != 'en'}
    with store.conn:
        store.conn.execute('UPDATE posts SET headline=?,summary=?,translations=? WHERE id=?',
                           ('原本的標題', '原本的摘要', json.dumps(translations), latest.id))
    captured = []
    original_render_report = site.CardRenderer.render_report
    def capture(renderer, event, container, post, language, *, theme="light"):
        if post.id == latest.id:
            captured.append(post.translations['en'])
        return original_render_report(renderer, event, container, post, language, theme=theme)
    monkeypatch.setattr(site.CardRenderer, 'render_report', capture)
    site.build(store, cfg)
    doc = html(cfg.site_dir / 'index.html')
    assert doc.select_one('h3').get_text() == 'English translation pending'
    assert 'Open the original or choose another language.' in doc.select_one('p.summary').get_text()
    assert captured[0]['headline'] == 'English translation pending'
    assert '原本的' not in (cfg.site_dir / 'feed.xml').read_text()
    saved = store.conn.execute('SELECT translations FROM posts WHERE id=?', (latest.id,)).fetchone()[0]
    assert 'en' not in json.loads(saved)


SITEMAP = '{http://www.sitemaps.org/schemas/sitemap/0.9}'


def sitemap_urls(cfg):
    tree = ElementTree.parse(cfg.site_dir / 'sitemap.xml').getroot()
    assert tree.tag == SITEMAP + 'urlset'
    assert not tree.findall(f'{SITEMAP}url/{SITEMAP}lastmod')
    return [node.findtext(SITEMAP + 'loc') for node in tree.findall(SITEMAP + 'url')]


def test_incomplete_story_editions_are_noindex_until_their_translation_is_stored(published_site):
    store, cfg, _, entries, _ = published_site
    latest = entries[-1][0]
    complete = {key: value for key, value in latest.translations.items() if key in ('zh-TW', 'ko')}
    with store.conn:
        store.conn.execute('UPDATE posts SET translations=? WHERE id=?', (json.dumps(complete), latest.id))
    site.build(store, cfg)
    story = cfg.site_url + f'/posts/{latest.id}/'
    for language, (page, _) in EDITIONS.items():
        doc = html(cfg.site_dir / 'posts' / str(latest.id) / page)
        assert doc.select_one('link[rel="canonical"]')['href'] == story + page
        alternates = {node['hreflang']: node['href'] for node in doc.select('link[rel="alternate"][hreflang]')}
        if language in complete:
            assert not doc.select('meta[name="robots"]')
            assert alternates == {code: story + EDITIONS[code][0] for code in complete}
        else:
            assert doc.select_one('meta[name="robots"]')['content'] == 'noindex'
            assert alternates == {}
        # Discovery pages remain complete in every interface language.
        home = html(cfg.site_dir / page)
        assert not home.select('meta[name="robots"]')
        assert set(node['hreflang'] for node in home.select('link[rel="alternate"][hreflang]')) == set(EDITIONS)
    urls = sitemap_urls(cfg)
    assert [url for url in urls if f'/posts/{latest.id}/' in url] == [story + EDITIONS[code][0] for code in complete]
    # Completing the translation restores the edition without manual steps.
    with store.conn:
        store.conn.execute('UPDATE posts SET translations=? WHERE id=?', (json.dumps(latest.translations), latest.id))
    site.build(store, cfg)
    for page, _ in EDITIONS.values():
        assert not html(cfg.site_dir / 'posts' / str(latest.id) / page).select('meta[name="robots"]')
    assert sorted(url for url in sitemap_urls(cfg) if f'/posts/{latest.id}/' in url) == sorted(
        story + page for page, _ in EDITIONS.values())


def test_sitemap_lists_only_indexable_canonical_public_pages_and_robots_points_to_it(published_site):
    _, cfg, _, entries, _ = published_site
    urls = sitemap_urls(cfg)
    assert len(urls) == len(set(urls)) == len(EDITIONS) * (1 + len(entries))
    assert {cfg.site_url + '/' + page for page, _ in EDITIONS.values()} <= set(urls)
    for url in urls:
        doc = html(local_path(cfg, url))
        assert doc.select_one('link[rel="canonical"]')['href'] == url
        assert not doc.select('meta[name="robots"]')
        assert not url.endswith('index.en.html')
        assert not any(private in url for private in ('/write', '/submit', '/auth/', '/projects', '/sources/', '/tags/'))
    robots = (cfg.site_dir / 'robots.txt').read_text()
    assert robots.splitlines()[-1] == f'Sitemap: {cfg.site_url}/sitemap.xml'
    assert 'User-agent: *' in robots and 'Disallow' not in robots


def test_source_rename_keeps_same_url_and_source_history(published_site):
    store, cfg, container, entries, _ = published_site
    before = html(cfg.site_dir / "index.html").select_one("a.channel")["href"]
    store.upsert_container(replace(container, name="Renamed 日本 한국"))
    site.build(store, cfg, limit=1)
    channel = html(cfg.site_dir / "index.html").select_one("a.channel")
    assert channel["href"] == before
    source_page = local_path(cfg, urljoin(cfg.site_url + "/", channel["href"]))
    doc = html(source_page)
    assert "Renamed 日本 한국" in doc.title.get_text()
    assert {node["id"] for node in doc.select("article")} == {str(post.id) for post, _ in entries}


def test_all_local_links_and_branding_assets_exist(published_site):
    _, cfg, _, _, _ = published_site
    for path in cfg.site_dir.rglob("*.html"):
        doc = html(path)
        page_url = cfg.site_url + "/" + path.relative_to(cfg.site_dir).as_posix()
        for node in doc.select("a[href], link[href], script[src], img[src]"):
            url = urljoin(page_url, node.get("href") or node.get("src"))
            if urlsplit(url).netloc == urlsplit(cfg.site_url).netloc:
                if urlsplit(url).path == urlsplit(cfg.site_url).path.rstrip('/') + '/write':
                    continue  # Dynamic Flask route, covered by test_community.
                assert local_path(cfg, url).is_file(), (path, url)
        assert doc.select_one('link[rel="icon"]')
        assert doc.select_one("a.wordmark img")
        image = doc.select_one('meta[property="og:image"]')["content"]
        assert local_path(cfg, image).is_file()
        for node in doc.select('meta[property="og:url"], link[rel="canonical"]'):
            assert local_path(cfg, node.get("content") or node.get("href")).is_file()


def test_reading_assets_and_self_hosted_fonts_are_published(published_site):
    _, cfg, _, _, _ = published_site
    for asset in ("style.css", "theme-transition.css", "enchantment.css", "language.css", "language.js", "theme.js",
                  "enchantment.js", "reading.js"):
        assert (cfg.site_dir / asset).stat().st_size > 0
    # Font URLs are resolved relative to the stylesheet, including nested pages.
    css = (cfg.site_dir / "style.css").read_text()
    fonts = [url for url in re.findall(r'''url\(["']?([^"')]+)''', css) if url.endswith(".woff2")]
    assert fonts, "The reading fonts must be part of the generated release"
    for font in fonts:
        assert not urlsplit(font).scheme, "Reading should not require an external font service"
        assert (cfg.site_dir / font).read_bytes().startswith(b"wOF2")
    for path in cfg.site_dir.rglob("*.html"):
        if path.name == 'ppt.html':
            continue  # The presentation has its own controls and layout tests.
        doc = html(path)
        theme = doc.select_one('script[src$="theme.js"]')
        stylesheet = doc.select_one('link[rel="stylesheet"]')
        version = hashlib.sha256((cfg.site_dir / 'style.css').read_bytes()).hexdigest()[:12]
        assert urlsplit(stylesheet['href']).query == f'v={version}'
        assert theme and not theme.has_attr("defer") and not theme.has_attr("async")
        assert list(doc.head.children).index(theme) < list(doc.head.children).index(stylesheet)
        reading = doc.select_one('script[src$="reading.js"]')
        language = doc.select_one('script[src$="language.js"]')
        assert reading.has_attr("defer")
        assert language.has_attr("defer")
        assert not language.has_attr("blocking")
        scripts = list(doc.select("script[src]"))
        assert scripts.index(reading) < scripts.index(language)


def test_images_open_with_named_in_page_controls_in_every_edition_and_page(published_site):
    from rep0rter.i18n import COPY

    _, cfg, _, _, _ = published_site
    assert (cfg.site_dir / "image-viewer.js").stat().st_size > 0
    page_kinds = set()
    languages = set()
    for path in cfg.site_dir.rglob("*.html"):
        if path.name == 'ppt.html':
            continue  # The presentation has its own controls and layout tests.
        doc = html(path)
        language = doc.html["lang"]
        languages.add(language)
        page_kinds.update(doc.body.get("class", []))
        page_url = cfg.site_url + "/" + path.relative_to(cfg.site_dir).as_posix()
        script = doc.select_one('script[src$="image-viewer.js"]')
        assert script and script.has_attr("defer")
        assert local_path(cfg, urljoin(page_url, script["src"])).is_file()

        viewers = doc.select("dialog#image-viewer")
        assert len(viewers) == 1
        viewer = viewers[0]
        assert not viewer.has_attr("open")
        assert doc.find(id=viewer["aria-labelledby"]).get_text(strip=True) == COPY[language]["view_image"]
        close = viewer.select_one("button[data-viewer-close]")
        assert close["type"] == "button"
        assert close["aria-label"] == COPY[language]["close_image"]
        # Shared modal content must be populated only on opening: article
        # withdrawal can then remove all source-specific image metadata.
        assert not viewer.select_one("[data-viewer-image]").has_attr("src")
        assert viewer.select_one("[data-viewer-image]")["alt"] == ""
        assert not viewer.select_one("[data-viewer-caption]").get_text(strip=True)
        assert not viewer.select_one("[data-viewer-download]").has_attr("href")
        assert viewer.select_one("[data-viewer-download]").has_attr("download")

        images = doc.select("article img.source-card")
        assert images
        assert len(doc.select("[data-image-view]")) == len(images)
        for image in images:
            assert image.parent.name == "picture"
            trigger = image.parent.parent
            assert trigger.name == "button", "Image clicks must not navigate to raw files"
            assert trigger["type"] == "button"
            assert trigger.has_attr("data-image-view") and trigger.has_attr("disabled")
            assert trigger["aria-haspopup"] == "dialog"
            assert trigger["aria-controls"] == viewer["id"]
            assert trigger["aria-label"].strip()
            assert not trigger.has_attr("href")
            assert trigger["data-image-src"] == image["src"]
            assert trigger["data-image-light"] == image["src"]
            assert trigger["data-image-dark"] != trigger["data-image-light"]
            source = image.parent.select_one("source[data-theme-source]")
            assert source["media"] == "(prefers-color-scheme: dark)"
            assert source["srcset"] == trigger["data-image-dark"]
            for attribute in ("data-image-light", "data-image-dark"):
                assert local_path(cfg, urljoin(page_url, trigger[attribute])).is_file()
        for download in doc.select('article a[download]'):
            assert download["href"] == download["data-image-light"]
            assert download["data-image-dark"] != download["data-image-light"]
            for attribute in ("data-image-light", "data-image-dark"):
                assert local_path(cfg, urljoin(page_url, download[attribute])).is_file()
    assert languages == set(EDITIONS)
    assert page_kinds == {"page-home", "page-source", "page-story"}


def test_emergency_withdrawal_leaves_no_popup_image_metadata_in_cached_pages(published_site):
    from rep0rter.policy import add_rule, redact

    store, cfg, container, entries, rendered_ids = published_site
    image_names = {
        urlsplit(trigger[attribute]).path.rsplit("/", 1)[-1]
        for path in cfg.site_dir.rglob("*.html")
        for trigger in html(path).select("[data-image-view]")
        for attribute in ("data-image-light", "data-image-dark")
    }
    assert image_names
    assert any(name.endswith("-dark.png") for name in image_names)
    assert all((cfg.site_dir / "cards" / name).is_file() for name in image_names)
    release = cfg.site_dir.resolve()
    previous_rendered = list(rendered_ids)
    add_rule(store, "container", container.id)
    redact(store, [event.id for _, event in entries])
    assert cfg.site_dir.resolve() == release
    assert rendered_ids == previous_rendered
    for path in cfg.site_dir.rglob("*.html"):
        cached = path.read_text(encoding="utf-8")
        assert not html(path).select("[data-image-view], [data-image-src], [data-image-light], [data-image-dark], [data-theme-source]")
        assert not any(name in cached for name in image_names), path
    assert all(not (release / "cards" / name).exists() for name in image_names)


def test_reading_is_available_without_javascript_and_controls_are_labeled(published_site):
    from rep0rter.i18n import COPY

    _, cfg, _, _, _ = published_site
    for path in cfg.site_dir.rglob("*.html"):
        if path.name == 'ppt.html':
            continue  # The presentation has its own controls and layout tests.
        doc = html(path)
        copy = COPY[doc.html["lang"]]
        controls = doc.select_one("[data-theme-controls]")
        assert controls.has_attr("hidden")
        assert controls.name == 'details'
        trigger = controls.select_one('summary[data-theme-trigger]')
        assert trigger['aria-label'] == copy['appearance']
        assert not doc.select('[data-theme-cycle], .glass-indicator, .has-glass-indicator')
        assert controls.select_one('[aria-pressed="true"]')['data-theme-choice'] == 'system'
        for mode in ('light', 'dark', 'system'):
            assert trigger['data-theme-' + mode] == copy['theme_' + mode]
            assert controls.select_one(f'[data-theme-choice="{mode}"]').get_text(strip=True) == copy['theme_' + mode]
        assert not doc.select("article[hidden], .day[hidden]")
        # Story pages promote the report headline to the page's h1.
        assert all(article.select_one("h1, h3").get_text().strip() for article in doc.select("article"))
        if "posts" in path.parts:
            assert doc.select_one("[data-search-form]") is None
            continue
        form = doc.select_one("[data-search-form]")
        assert form.has_attr("hidden")
        input_ = form.select_one('input[type="search"]')
        assert form.find("label", attrs={"for": input_["id"]}).get_text(strip=True) == copy["search_label"]
        assert input_["placeholder"] == copy["search_placeholder"]
        status = doc.find(id=input_["aria-describedby"])
        assert status["aria-live"] == "polite"
        assert status["data-result-template"] == copy["search_results"]
        assert "{count}" in status["data-result-template"]
        assert status.has_attr("hidden")
        assert doc.select_one("[data-no-results]").has_attr("hidden")
        for day in doc.select(".day"):
            assert int(day.select_one(".day-count").get_text()) == len(day.select("article"))


def test_failed_generation_keeps_complete_previous_release(published_site,monkeypatch):
    store,cfg,_,_,_=published_site
    old_target=cfg.site_dir.resolve()
    old_page=(cfg.site_dir/'index.html').read_bytes()
    def broken(*args,**kwargs):
        raise RuntimeError('renderer unavailable')
    monkeypatch.setattr(site.CardRenderer,'render',broken)
    with pytest.raises(RuntimeError): site.build(store,cfg)
    assert cfg.site_dir.resolve()==old_target
    assert (cfg.site_dir/'index.html').read_bytes()==old_page
    assert len(list((cfg.data_dir/'.site-releases').iterdir()))==1


@pytest.mark.parametrize('state', ['unknown', 'partial', 'stale', 'complete'])
def test_source_freshness_is_not_confused_with_site_generation(published_site, state):
    from rep0rter.i18n import COPY
    store, cfg, _, _, _ = published_site
    last_complete = time.time() - (10000 if state == 'stale' else 60)
    health = {} if state == 'unknown' else {
        'healthy': state != 'partial', 'last_healthy_at': last_complete,
    }
    store.set_kv('collector_health', json.dumps(health))
    site.build(store, cfg)
    for language, (page, _) in EDITIONS.items():
        doc = html(cfg.site_dir / page)
        notice = doc.select_one('.source-update-status')
        if state == 'complete':
            assert notice is None
        else:
            assert notice.get_text() == COPY[language]['collection_delayed']
        footer = doc.footer.get_text()
        assert COPY[language]['updated'] in footer
        if state == 'unknown':
            assert COPY[language]['healthy'] not in footer
        else:
            assert COPY[language]['healthy'] + ' ' + site._fmt_local(last_complete) in footer


def link_revisions(store, entries):
    from rep0rter import stories
    stories.ensure(store)
    old, original = entries[0]
    with store.conn:
        store.conn.execute('INSERT INTO stories VALUES(?,?,?)', ('test-revisions', 1, original.id))
        for revision, (post, event) in enumerate(entries, 1):
            event = replace(event, text=event.text + f' Revision {revision}')
            store.upsert_events([event])
            store.conn.execute('INSERT INTO story_events VALUES(?,?,?,?)',
                               (event.id, 'test-revisions', stories.fingerprint(event), 1))
            store.conn.execute('INSERT INTO story_posts VALUES(?,?,?,?,?,?)',
                               ('test-revisions', revision, post.id, stories.fingerprint(event), json.dumps([event.id]), post.published_at))


def test_superseded_pages_cards_and_feeds_link_latest_without_repeating_stale_og(published_site):
    from rep0rter.i18n import COPY
    store, cfg, _, entries, _ = published_site
    link_revisions(store, entries)
    old, latest = entries[0][0], entries[-1][0]
    site.build(store, cfg)
    for language, (page, feed) in EDITIONS.items():
        old_path = cfg.site_dir / 'posts' / str(old.id) / page
        old_url = cfg.site_url + f'/posts/{old.id}/{page}'
        expected = cfg.site_url + f'/posts/{latest.id}/{page}'
        doc = html(old_path)
        notice = doc.select_one('.revision-notice')
        assert COPY[language]['superseded'] in notice.get_text()
        assert urljoin(old_url, notice.a['href']) == expected
        assert not doc.select_one('details.previous-summary').has_attr('open')
        assert doc.select_one('details.previous-summary .summary').get_text() == old.translations[language]['summary']
        assert COPY[language]['previous_report'] in doc.title.get_text()
        for node in doc.select('meta[name="description"], meta[property="og:description"]'):
            assert COPY[language]['superseded'] in node['content']
            assert latest.translations[language]['summary'] in node['content']
            assert old.translations[language]['summary'] not in node['content']
        assert not html(cfg.site_dir / 'posts' / str(latest.id) / page).select_one('.revision-notice')
        old_card = html(cfg.site_dir / page).find('article', id=str(old.id))
        assert old_card.select_one('.revision-notice a')['href'] == f'posts/{latest.id}/{page}'
        assert not html(cfg.site_dir / page).select('[data-preview-post-id]')
        items = ElementTree.parse(cfg.site_dir / feed).findall('channel/item')
        assert {item.findtext('guid') for item in items} == {str(old.id), str(latest.id)}
        description = next(item.findtext('description') for item in items if item.findtext('guid') == str(old.id))
        assert description.startswith(COPY[language]['superseded'])
        assert expected in description
        assert expected in sitemap_urls(cfg) and old_url not in sitemap_urls(cfg)
        assert not doc.select('meta[name="robots"]')


def test_latest_revision_link_does_not_point_to_withdrawn_content(published_site):
    from rep0rter.policy import add_rule, redact
    store, cfg, _, entries, _ = published_site
    link_revisions(store, entries)
    old, latest_event = entries[0][0], entries[-1][1]
    add_rule(store, 'event', latest_event.id)
    redact(store, [latest_event.id])
    site.build(store, cfg)
    for _, (page, _) in EDITIONS.items():
        old_doc = html(cfg.site_dir / 'posts' / str(old.id) / page)
        assert not old_doc.select_one('.revision-notice')
        assert old_doc.select_one('.summary')


def test_withdrawal_removes_all_editions_feeds_assets_and_prior_releases(published_site):
    from rep0rter.policy import add_rule,redact
    store,cfg,_,entries,_=published_site
    removed,event=entries[-1]
    add_rule(store,'event',event.id)
    redact(store,[event.id])
    site.build(store,cfg)
    assert len(list((cfg.data_dir/'.site-releases').iterdir()))==1
    for _,(page,feed) in EDITIONS.items():
        doc=html(cfg.site_dir/'posts'/str(removed.id)/page)
        assert not doc.select('article,blockquote,meta[property="og:image"]')
        assert removed.headline not in doc.get_text()
        assert not html(cfg.site_dir/page).find('article',id=str(removed.id))
        assert str(removed.id) not in [item.findtext('guid') for item in ElementTree.parse(cfg.site_dir/feed).findall('channel/item')]
    assert not (cfg.site_dir/'cards'/(hashlib.sha256(event.id.encode()).hexdigest()+'.png')).exists()


def test_withdrawn_pages_keep_localized_navigation_and_appearance_assets(published_site):
    from rep0rter.i18n import COPY
    from rep0rter.policy import add_rule, redact

    store, cfg, _, entries, _ = published_site
    removed, event = entries[-1]
    add_rule(store, "event", event.id)
    redact(store, [event.id])
    site.build(store, cfg)
    for language, (page, _) in EDITIONS.items():
        path = cfg.site_dir / "posts" / str(removed.id) / page
        doc = html(path)
        assert doc.html["lang"] == language
        assert doc.h1.get_text() == COPY[language]["withdrawn"]
        assert doc.select_one("[data-theme-controls]").has_attr("hidden")
        assert doc.select_one('meta[name="robots"]')["content"] == "noindex"
        languages = doc.select("a[data-language]")
        assert {link["data-language"] for link in languages} == set(EDITIONS)
        assert doc.select_one('[aria-current="page"]')["data-language"] == language
        assert doc.select_one('script[src$="theme.js"]')
        page_url = cfg.site_url + "/" + path.relative_to(cfg.site_dir).as_posix()
        for node in doc.select("a[href], link[href], script[src]"):
            assert local_path(cfg, urljoin(page_url, node.get("href") or node.get("src"))).is_file()


@pytest.mark.parametrize('remove_all', [False, True])
def test_emergency_withdrawal_scrubs_home_highlights_when_rebuild_fails(published_site, monkeypatch, remove_all):
    from rep0rter.policy import add_rule, redact

    store, cfg, _, entries, _ = published_site
    site.build(store, cfg)
    release = cfg.site_dir.resolve()
    removed = entries if remove_all else entries[-1:]
    for _, event in removed:
        add_rule(store, 'event', event.id)
    redact(store, [event.id for _, event in removed])

    def unavailable(*args, **kwargs):
        raise RuntimeError('Generator unavailable')

    monkeypatch.setattr(site, '_build', unavailable)
    with pytest.raises(RuntimeError, match='Generator unavailable'):
        site.build(store, cfg)
    assert cfg.site_dir.resolve() == release
    for language, (page, _) in EDITIONS.items():
        doc = html(cfg.site_dir / page)
        assert not doc.select('[data-preview-post-id]')
        remaining = [node['id'] for node in doc.select('article')]
        assert remaining == ([] if remove_all else [str(entries[0][0].id)])
        for post, _ in removed:
            assert post.translations[language]['headline'] not in doc.get_text()
            assert post.translations[language]['summary'] not in doc.get_text()
            assert not doc.select(f'a[href="posts/{post.id}/{page}"]')
            assert not doc.find('article', id=str(post.id))
        if not remove_all:
            assert doc.find('article', id=str(entries[0][0].id))
    urls = sitemap_urls(cfg)
    assert {cfg.site_url + '/' + page for page, _ in EDITIONS.values()} <= set(urls)
    for post, _ in removed:
        assert not [url for url in urls if f'/posts/{post.id}/' in url]
    assert bool([url for url in urls if f'/posts/{entries[0][0].id}/' in url]) == (not remove_all)


def test_source_optout_scrubs_cached_pages_and_keeps_styled_tombstones_without_rebuild(published_site):
    from html import unescape

    from rep0rter.i18n import COPY
    from rep0rter.policy import add_rule, redact

    store, cfg, container, entries, rendered_ids = published_site
    source_pages = {}
    for language, (page, _) in EDITIONS.items():
        source_url = html(cfg.site_dir / page).select_one("a.channel")["href"]
        source_pages[language] = local_path(cfg, urljoin(cfg.site_url + "/", source_url))
        before = unescape(source_pages[language].read_text())
        assert container.name in before
        assert all(post.translations[language]["headline"] in before for post, _ in entries)
    previous_rendered = list(rendered_ids)
    release = cfg.site_dir.resolve()

    # Emergency policy cleanup must protect the existing release even when the
    # normal generator cannot run. The fixture has several reports per source.
    add_rule(store, "container", container.id)
    assert set(redact(store, [event.id for _, event in entries])) == {event.id for _, event in entries}
    assert cfg.site_dir.resolve() == release
    assert rendered_ids == previous_rendered

    for language, (page, _) in EDITIONS.items():
        cached = unescape(source_pages[language].read_text())
        assert container.name not in cached
        assert not html(source_pages[language]).select("article")
        for cached_path in (source_pages[language], cfg.site_dir / page):
            scrubbed = html(cached_path)
            assert not scrubbed.select('[data-author], [data-author-label], [data-source-label], [data-topics]')
            for facet in ('topic', 'author', 'source'):
                assert all(option['value'] == '' for option in scrubbed.select(f'[data-filter="{facet}"] option'))
        for post, event in entries:
            for private_text in (event.author_name, event.text, post.headline, post.summary,
                                 post.translations[language]["headline"], post.translations[language]["summary"]):
                assert private_text not in cached
            path = cfg.site_dir / "posts" / str(post.id) / page
            tombstone = html(path)
            assert tombstone.html["lang"] == language
            assert tombstone.h1.get_text() == COPY[language]["withdrawn"]
            assert tombstone.select_one('meta[name="robots"]')["content"] == "noindex"
            assert not tombstone.select('article, blockquote, meta[property="og:image"]')
            assert tombstone.select_one('script[src$="theme.js"]')
            assert tombstone.select_one('link[rel="stylesheet"][href$="style.css"]')
            languages = tombstone.select("nav a[lang]")
            assert {link["lang"] for link in languages} == set(EDITIONS)
            assert tombstone.select_one('[aria-current="page"]')["lang"] == language
            page_url = cfg.site_url + "/" + path.relative_to(cfg.site_dir).as_posix()
            for node in tombstone.select("a[href], link[href], script[src]"):
                assert local_path(cfg, urljoin(page_url, node.get("href") or node.get("src"))).is_file()


def test_masthead_puts_one_search_between_brand_and_compact_controls(published_site):
    from rep0rter.i18n import page_name

    _, cfg, _, _, _ = published_site
    for path in cfg.site_dir.rglob('*.html'):
        if path.name == 'ppt.html':
            continue  # The presentation has its own controls and layout tests.
        doc = html(path)
        masthead = doc.select_one('.masthead')
        form = masthead.select_one('form[role="search"]')
        assert len(doc.select('#story-search')) == 1
        assert form.select_one('#story-search')['name'] == 'q'
        children = masthead.find_all(recursive=False)
        assert children[0].get('class') == ['wordmark']
        assert children[1] is form
        assert 'masthead-actions' in children[2].get('class', [])
        assert len(children[2].select('details.language-menu')) == 1
        assert len(children[2].select('a[data-language]')) == 4
        assert len(children[2].select('details.theme-menu')) == 1
        assert len(children[2].select('button[data-theme-choice]')) == 3
        page_url = cfg.site_url + '/' + path.relative_to(cfg.site_dir).as_posix()
        assert local_path(cfg, urljoin(page_url, form['action'])) == cfg.site_dir / page_name(doc.html['lang'])
        assert form['method'] == 'get'
        if 'posts' in path.parts:
            # Story search remains a usable native form that returns home.
            assert not form.has_attr('hidden')
            assert not form.has_attr('data-search-form')
        else:
            assert form.has_attr('data-search-form')


def test_facet_metadata_stays_in_removable_articles_and_selects_start_empty(published_site):
    _, cfg, _, entries, _ = published_site
    posts = {str(post.id): (post, event) for post, event in entries}
    metadata = ('data-post-id', 'data-date', 'data-timestamp', 'data-author',
                'data-author-label', 'data-source-label', 'data-topics')
    for path in cfg.site_dir.rglob('*.html'):
        if path.name == 'ppt.html':
            continue  # The presentation has its own controls and layout tests.
        doc = html(path)
        for attribute in metadata:
            assert all(node.name == 'article' for node in doc.select(f'[{attribute}]'))
        for article in doc.select('article'):
            post, event = posts[article['data-post-id']]
            assert float(article['data-timestamp']) == (event.ts if 'sources' in path.parts else post.published_at)
            assert article['data-author-label'] == event.author_name
            assert article['data-author']
            assert article['data-source']
            day_heading = article.find_parent('section', class_='day').select_one('.day-heading time')
            # Story pages show the event date inside the article instead of a day heading.
            if day_heading:
                assert article['data-date'] == day_heading['datetime']
            else:
                assert 'posts' in path.parts and article.select_one('.story-date')['datetime']
            assert isinstance(json.loads(article['data-topics']), list)
        if 'posts' in path.parts:
            assert doc.select_one('[data-filters]') is None
            continue
        filters = doc.select_one('[data-filters]')
        assert filters.has_attr('hidden')
        assert doc.select_one('#news')['tabindex'] == '-1'
        assert {node['data-filter'] for node in filters.select('[data-filter]')} == {
            'period', 'topic', 'author', 'source', 'sort', 'from', 'to',
        }
        # Populate options only from articles still present after emergency cleanup.
        for facet in ('topic', 'author', 'source'):
            options = filters.select(f'[data-filter="{facet}"] option')
            assert len(options) == 1
            assert options[0]['value'] == ''


def test_search_finds_all_published_editions_and_participation_without_source_bodies(published_site):
    store, cfg, _, entries, _ = published_site
    post, event = entries[-1]
    participation = 'Join the accessibility mapping sprint'
    store.upsert_events([replace(event, meta={'take_part': participation,
                                             'internal_note': 'unpublished-private-note'})])
    site.build(store, cfg)

    indexes = []
    for page, _ in EDITIONS.values():
        doc = html(cfg.site_dir / page)
        article = doc.find('article', id=str(post.id))
        index = article['data-search']
        indexes.append(index)
        for translation in post.translations.values():
            assert translation['headline'] in index
            assert translation['summary'] in index
        assert participation in index
        assert event.text not in index
        assert 'unpublished-private-note' not in index
        assert not article.select('script, img[onerror]')
    assert len(set(indexes)) == 1


def test_emergency_withdrawal_removes_every_language_from_search_index(published_site):
    from rep0rter.policy import add_rule, redact

    store, cfg, _, entries, _ = published_site
    post, event = entries[-1]
    site.build(store, cfg)
    add_rule(store, 'event', event.id)
    redact(store, [event.id])

    for path in cfg.site_dir.rglob('*.html'):
        indexes = [node['data-search'] for node in html(path).select('[data-search]')]
        for translation in post.translations.values():
            assert all(translation['headline'] not in index for index in indexes), path
            assert all(translation['summary'] not in index for index in indexes), path


def test_batch_timestamps_keep_latest_preview_feed_and_home_window_in_same_order(published_site):
    store, cfg, _, entries, _ = published_site
    with store.conn:
        store.conn.execute('UPDATE posts SET published_at=?', (1700000100,))
    newest = entries[-1][0]
    site.build(store, cfg, limit=1)

    for page, feed in EDITIONS.values():
        doc = html(cfg.site_dir / page)
        assert [article['data-post-id'] for article in doc.select('article')] == [str(newest.id)]
        assert ElementTree.parse(cfg.site_dir / feed).findtext('channel/item/guid') == str(newest.id)


@pytest.mark.parametrize('metadata,stamp,expected', [
    ({'date_precision': 'day', 'feed_format': 'code4japan-json'},
     '2026-09-18T00:00:00+09:00', '2026-09-18'),
    ({'date_precision': 'day', 'source_date': '2026-09-18', 'date_timezone': 'unspecified'},
     '2026-09-18T00:00:00+00:00', '2026-09-18'),
    ({}, '2026-09-18T09:30:00+09:00', '2026-09-18 08:30'),
])
def test_source_timelines_preserve_day_precision_and_original_calendar_date(published_site, metadata, stamp, expected):
    store, cfg, _, entries, _ = published_site
    post, event = entries[-1]
    with store.conn:
        store.conn.execute('UPDATE events SET ts=?, meta=? WHERE id=?',
                           (datetime.fromisoformat(stamp).timestamp(), json.dumps(metadata), event.id))
        store.conn.execute('UPDATE events SET ts=? WHERE id=?',
                           (datetime.fromisoformat('2026-09-17T23:30:00+08:00').timestamp(), entries[0][1].id))
    site.build(store, cfg)

    for page, _ in EDITIONS.values():
        home = html(cfg.site_dir / page)
        article = home.find('article', id=str(post.id))
        source = html(cfg.site_dir / article.select_one('.channel')['href'])
        detail = html(cfg.site_dir / 'posts' / str(post.id) / page)
        for doc in (home, source, detail):
            shown = doc.find('article', id=str(post.id)).select_one('.meta time')
            assert shown.get_text() == expected
            assert shown['datetime'] == (expected if ' ' not in expected else expected.replace(' ', 'T') + ':00+08:00')
        timeline_article = source.find('article', id=str(post.id))
        assert timeline_article['data-date'] == '2026-09-18'
        assert timeline_article.find_parent('section', class_='day').select_one('time')['datetime'] == '2026-09-18'
        assert [heading.get_text() for heading in source.select('.day-heading time')] == ['2026-09-18', '2026-09-17']


def test_source_examples_are_removed_from_every_public_output_after_rebuild(published_site):
    store, cfg, _, entries, rendered_ids = published_site
    removed, event = entries[-1]
    kept, _ = entries[0]
    container = Container(id="slack:C_SAMPLE", source="slack", name="sampleonlychannel")
    store.upsert_container(container)
    event = replace(event, container_id=container.id, author_name="Sample-only author",
                    text="Sample-only content #sampleonlytag")
    store.upsert_events([event])
    with store.conn:
        store.conn.execute("UPDATE events SET container_id=? WHERE id=?", (container.id, event.id))
    # Begin with a published generation so stale pages and both image themes exist.
    site.build(store, cfg)
    sample_doc = html(cfg.site_dir / "posts" / str(removed.id) / "index.html")
    source_path = sample_doc.select_one("a.channel")["href"].removeprefix("../../")
    old_cards = {
        hashlib.sha256(event.id.encode()).hexdigest() + suffix + ".png"
        for suffix in ("", "-dark")
    } | {f"report-{removed.id}-en{suffix}.png" for suffix in ("", "-dark")}
    assert all((cfg.site_dir / "cards" / name).exists() for name in old_cards)
    for page, _ in EDITIONS.values():
        legacy = cfg.site_dir / "examples" / page
        legacy.parent.mkdir(exist_ok=True)
        legacy.write_text("Sample-only content", encoding="utf-8")
    with store.conn:
        store.conn.execute("UPDATE posts SET reasons=? WHERE id=?",
                           (json.dumps(["source_example"]), removed.id))
    rendered_ids.clear()

    for _ in range(2):
        site.build(store, cfg, limit=1)
        assert event.id not in rendered_ids
        assert not (cfg.site_dir / "examples").exists()
        assert not (cfg.site_dir / "posts" / str(removed.id)).exists()
        assert not (cfg.site_dir / source_path).parent.exists()
        assert not (cfg.site_dir / "tags" / "sampleonlytag").exists()
        assert not (cfg.site_dir / "tags" / "sampleonlychannel").exists()
        assert all(not (cfg.site_dir / "cards" / name).exists() for name in old_cards)
        for path in cfg.site_dir.rglob("*"):
            if path.suffix not in {".html", ".xml"}:
                continue
            content = path.read_text(encoding="utf-8")
            assert event.url not in content
            assert "Sample-only" not in content
            assert "sampleonly" not in content
            assert "examples/" not in content
            if path.suffix == ".html":
                assert not html(path).find("article", id=str(removed.id))
        for page, feed in EDITIONS.values():
            assert html(cfg.site_dir / page).find("article", id=str(kept.id))
            assert (cfg.site_dir / "posts" / str(kept.id) / page).exists()
            feed_items = ElementTree.parse(cfg.site_dir / feed).findall("channel/item")
            assert len(feed_items) == 1
            assert str(kept.id) == feed_items[0].findtext("guid")
    # Removing publication does not delete imported history or source records.
    assert store.get_event(event.id) is not None
    assert store.conn.execute("SELECT 1 FROM posts WHERE id=?", (removed.id,)).fetchone()


def test_legacy_notification_noise_disappears_from_all_editions_on_rebuild(published_site):
    store, cfg, _, entries, rendered_ids = published_site
    removed, event = entries[-1]
    kept, _ = entries[0]
    # Simulate a legacy published notice already persisted before the new gate.
    with store.conn:
        store.conn.execute('UPDATE events SET text=? WHERE id=?',
                           (('⣿⠿⢿⣦⣀\n' * 400) + 'Aline has *paused their notifications*', event.id))
    rendered_ids.clear()
    site.build(store, cfg)
    assert event.id not in rendered_ids
    assert not (cfg.site_dir / 'posts' / str(removed.id)).exists()
    assert '2 events · 1 stories' in html(cfg.site_dir / 'index.html').get_text()
    for path in cfg.site_dir.rglob('*'):
        if path.suffix in {'.html', '.xml'}:
            assert event.url not in path.read_text()
    for page, feed in EDITIONS.values():
        assert html(cfg.site_dir / page).find('article', id=str(kept.id))
        assert not html(cfg.site_dir / page).find('article', id=str(removed.id))
        items = ElementTree.parse(cfg.site_dir / feed).findall('channel/item')
        assert [item.findtext('guid') for item in items] == [str(kept.id)]
    assert store.get_event(event.id) is not None
    assert store.conn.execute('SELECT 1 FROM posts WHERE id=?', (removed.id,)).fetchone()


def test_source_examples_do_not_leak_through_story_history(published_site):
    from rep0rter import stories

    store, cfg, container, entries, _ = published_site
    link_revisions(store, entries)
    kept, _ = entries[0]
    removed, sample = entries[-1]
    evidence = Event(id="slack:C_TEST:evidence", source="slack", kind="message",
                     container_id=container.id, ts=1700000002, author_name="Independent evidence",
                     text="Independent source context", url="https://source.example.test/evidence")
    store.upsert_events([evidence])
    with store.conn:
        store.conn.execute("UPDATE posts SET reasons=? WHERE id=?",
                           (json.dumps(["source_example"]), removed.id))
        store.conn.execute("INSERT INTO story_events VALUES(?,?,?,?)",
                           (evidence.id, "test-revisions", stories.fingerprint(evidence), 1))

    site.build(store, cfg)

    for page, _ in EDITIONS.values():
        doc = html(cfg.site_dir / "posts" / str(kept.id) / page)
        assert not doc.select_one(".revision-notice")
        assert not doc.select_one(".story-revisions")
        assert not doc.find("a", href=sample.url)
        assert doc.select_one(f'.story-history a[href="{evidence.url}"]')
        assert not doc.find("a", href=f"../{removed.id}/{page}")


def test_source_example_url_shared_with_real_report_remains_available(published_site):
    store, cfg, _, entries, _ = published_site
    kept, real_event = entries[0]
    removed, sample = entries[-1]
    with store.conn:
        store.conn.execute("UPDATE events SET url=? WHERE id=?", (real_event.url, sample.id))
    link_revisions(store, [(kept, real_event), (removed, replace(sample, url=real_event.url))])
    with store.conn:
        store.conn.execute("UPDATE posts SET reasons=? WHERE id=?",
                           (json.dumps(["source_example"]), removed.id))

    site.build(store, cfg)

    for page, _ in EDITIONS.values():
        doc = html(cfg.site_dir / "posts" / str(kept.id) / page)
        assert doc.find("a", href=real_event.url)
        assert not (cfg.site_dir / "posts" / str(removed.id) / page).exists()


def test_only_source_examples_publish_an_empty_site_without_sample_assets(published_site):
    store, cfg, _, entries, rendered_ids = published_site
    with store.conn:
        store.conn.execute("UPDATE posts SET reasons=?", (json.dumps(["source_example"]),))
    rendered_ids.clear()

    site.build(store, cfg)

    assert rendered_ids == []
    assert not (cfg.site_dir / "examples").exists()
    assert not (cfg.site_dir / "posts").exists()
    assert not (cfg.site_dir / "sources").exists()
    assert not (cfg.site_dir / "tags").exists()
    assert not list((cfg.site_dir / "cards").glob("*.png"))
    for page, feed in EDITIONS.values():
        doc = html(cfg.site_dir / page)
        assert doc.select_one("main")
        assert not doc.select("article, [data-preview-post-id]")
        assert not ElementTree.parse(cfg.site_dir / feed).findall("channel/item")
    assert store.post_count() == len(entries)


def test_reader_login_links_and_assets_are_published(published_site):
    from urllib.parse import parse_qs
    store, cfg, _, entries, _ = published_site
    cfg = replace(cfg, site_url='https://example.test', google_client_id='offline-client',
                  google_client_secret='offline-secret', web_secret_key='offline-session-secret-' * 3)
    site.build(store, cfg)
    for asset in ('account.js', 'account.css', 'login.css'):
        assert (cfg.site_dir / asset).stat().st_size > 0
    for relative in ('index.zh-TW.html', f'posts/{entries[0][0].id}/index.ja.html'):
        doc = html(cfg.site_dir / relative)
        link = doc.select_one('a[data-sign-in]')
        assert link and 'projects' not in link['href']
        assert urljoin('https://example.test/' + relative, link['href']).startswith('https://example.test/auth/sign-in?')
        assert parse_qs(urlsplit(link['href']).query)['return_to'] == ['/' + relative]
        assert doc.select_one('script[src$="account.js"]')


def test_reader_entry_motion_and_filter_assets(published_site):
    _, cfg, _, entries, _ = published_site
    home = html(cfg.site_dir / 'index.html')
    detail = html(cfg.site_dir / f'posts/{entries[0][0].id}/index.html')
    assert home.html.has_attr('data-brand-entry')
    assert not detail.html.has_attr('data-brand-entry')
    assert not home.select('.edition-badge')
    scripts = [tag['src'] for tag in home.select('head script[src]')]
    assert scripts.index('theme.js') < scripts.index('entry-motion.js') < scripts.index('glass-motion.js')
    assert home.select_one('link[href="entry-motion.css"]')
    assert (cfg.site_dir / 'entry-motion.js').stat().st_size > 0
    assert (cfg.site_dir / 'entry-motion.css').stat().st_size > 0
    assert home.select_one('[data-filters] summary')


def test_public_presentation_contains_three_minute_talk_and_sourced_credits(published_site):
    from rep0rter.presentation import TEAM, SOURCES

    _, cfg, _, _, _ = published_site
    deck = html(cfg.site_dir / 'ppt.html')
    assert deck.html['lang'] == 'en'
    slides = deck.select('.ppt-slide')
    assert len(slides) == 6
    assert sum(int(slide['data-duration']) for slide in slides) == 180
    names = [person.get_text(strip=True) for person in deck.select('.ppt-team li a')]
    assert names == [person['name'] for person in TEAM]
    assert len(names) == 8
    assert 'Taiwan' in deck.select_one('#slide-2').get_text()
    for source in SOURCES:
        link = source['url']
        if link.startswith('/'):
            link = cfg.site_url + link
        assert deck.select_one(f'.ppt-communities a[href="{link}"]')
    iframe = deck.select_one('iframe[data-src]')
    assert iframe.has_attr('inert') and iframe['tabindex'] == '-1'
    assert local_path(cfg, iframe['data-src']).is_file()
    assert deck.select_one('[data-slide-prev]') and deck.select_one('[data-slide-next]')
    for asset in ('ppt.js', 'ppt.css'):
        assert (cfg.site_dir / asset).stat().st_size > 0


def test_home_and_feed_describe_taiwan_in_every_edition(published_site):
    _, cfg, _, _, _ = published_site
    for lang, local_name in [('zh-TW', '台灣'), ('en', 'Taiwan'), ('ja', '台湾'), ('ko', '대만')]:
        home, feed = EDITIONS[lang]
        page = html(cfg.site_dir / home)
        assert local_name in page.select_one('h1').get_text()
        assert page.select_one('footer a[href="https://g0v-tw.slack.com/archives/C069ARZJNE9"]')
        assert local_name in page.select_one('meta[name="description"]')['content']
        channel = ElementTree.parse(cfg.site_dir / feed).find('channel')
        assert local_name in channel.findtext('title') and local_name in channel.findtext('description')
