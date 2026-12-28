"""Four-language static site, permanent story/source pages, original cards and RSS."""
from __future__ import annotations

import hashlib
import logging
import tempfile
import shutil
import stat
import os
import uuid
import json
from ..runtime import locks as fcntl, services
from urllib.parse import quote, urlsplit

from datetime import datetime, timezone
from dataclasses import replace
from email.utils import format_datetime
from pathlib import Path

from jinja2 import Environment, PackageLoader, select_autoescape
from PIL import Image

from ..config import TAIPEI, Config
from ..i18n import COPY, LANGUAGES, feed_aliases, feed_name, page_aliases, page_name, post_text
from ..slack_text import to_plain
from ..sources import rss_byline
from ..store import Store
from ..topics import classify_topics, localized_topics
from .. import hashtags
from .cards import CardRenderer, identity_image
from .dates import event_date, event_date_text

log = logging.getLogger(__name__)
env = Environment(loader=PackageLoader("rep0rter", "templates"),
                  autoescape=select_autoescape(["html", "xml"]), trim_blocks=True, lstrip_blocks=True)


def _fmt_local(ts: float) -> str:
    return datetime.fromtimestamp(ts, TAIPEI).strftime("%Y-%m-%d %H:%M")


def _fmt_rfc822(ts: float) -> str:
    return format_datetime(datetime.fromtimestamp(ts, timezone.utc))


def _write(path: Path, content: str):
    runtime = services.get()
    if runtime is not None and hasattr(runtime, 'stage_site_text') and runtime.stage_site_text(path, content):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
    try:
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _author_avatar(event, cfg: Config) -> str:
    """Publish a validated local identity image, never a reader-side remote URL."""
    if not (event.meta.get("avatar_url") or event.meta.get("source_logo_url")):
        return ""
    data = identity_image(event, cfg)
    if not data:
        return ""
    filename = "avatar-" + hashlib.sha256(data).hexdigest()[:24] + ".png"
    folder = cfg.site_dir / "cards"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    runtime = services.get()
    if runtime is not None and hasattr(runtime, 'use_cached_card') and runtime.use_cached_card(path):
        return 'cards/' + filename
    if not path.exists():
        path.write_bytes(data)
    if runtime is not None and hasattr(runtime, 'stage_card'):
        runtime.stage_card(path)
    return "cards/" + filename


def _asset_size(path):
    runtime = services.get()
    return runtime.asset_size(path) if runtime is not None and hasattr(runtime, 'asset_size') else path.stat().st_size


def branding_paths() -> dict:
    """Shared immutable asset names for generated readers and account pages."""
    logo = Path(__file__).resolve().parents[2] / "assets" / "logo.png"
    if not logo.is_file():
        return {}
    version = hashlib.sha256(logo.read_bytes()).hexdigest()[:12]
    return {name: f"assets/{name}-{version}.png" for name in ("logo", "favicon", "social")}


def _branding(cfg: Config) -> dict:
    paths = branding_paths()
    if not paths:
        return {}
    logo = Path(__file__).resolve().parents[2] / "assets" / "logo.png"
    (cfg.site_dir / "assets").mkdir(exist_ok=True)
    with Image.open(logo) as original:
        for name, size in (("logo", 192), ("favicon", 32), ("social", 460)):
            image = original.convert("RGB")
            image.thumbnail((size, size))
            image.save(cfg.site_dir / paths[name])
    return paths


def _safe_url(url):
    try:
        p=urlsplit(url)
        return url if p.scheme in ('http','https') and p.hostname and not p.username and not p.password else ''
    except ValueError:
        return ''


def _filter_metadata(event, container):
    """Opaque facet identifiers scoped to the source, never raw account IDs."""
    channel = container.name if container else event.container_id
    identity = ([event.source, "account", event.author_id] if event.author_id else
                [event.source, "display", event.author_name, event.container_id])
    author_key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:20]
    source_key = hashlib.sha256((event.source + ":" + event.container_id).encode()).hexdigest()[:20]
    label = event.author_name or channel
    if event.source == 'rss':
        label = rss_byline(event.author_name, container)
    return {"filter_author": author_key,
            "filter_author_label": label,
            "filter_source": source_key}


def _display_text(post, language):
    if language == 'en':
        translated = post.translations.get('en')
        if not isinstance(translated, dict) or not all(
            isinstance(translated.get(field), str) and translated[field].strip()
            for field in ('headline', 'summary')
        ):
            return COPY['en']['pending_headline'], COPY['en']['pending_summary'], False
    return post_text(post, language)


def _complete_languages(post) -> list[str]:
    """Editions showing their own stored translation, not pending or fallback text."""
    return [language for language in LANGUAGES if _display_text(post, language)[2]]


def _search_text(post, event, source_label, tags):
    """Keep published wording searchable when readers change their edition."""
    parts = [source_label, event.author_name, *tags]
    for language in LANGUAGES:
        headline, summary, _ = _display_text(post, language)
        parts.extend((headline, summary))
    participation = event.meta.get('take_part')
    if isinstance(participation, str):
        parts.append(participation)
    # Index only wording already shown by the reader, not complete source bodies
    # or arbitrary metadata. Shared translations/fallbacks need appear only once.
    return ' '.join(dict.fromkeys(part.strip() for part in parts
                                   if isinstance(part, str) and part.strip()))


def _build(store: Store, cfg: Config, limit: int = 300) -> Path:
    cfg.ensure_dirs()
    # Homepage is bounded; permanent pages survive falling out of that window.
    all_rows = store.recent_posts(limit=-1)
    examples = [row for row in all_rows if 'source_example' in row[0].reasons]
    rows = sorted((row for row in all_rows if 'source_example' not in row[0].reasons),
                  key=lambda row: (row[0].published_at, row[0].id), reverse=True)
    visible_post_ids = {post.id for post, _, _ in rows}
    # Historical examples must not leak through another report's revision/source links.
    example_urls = {event.url for _, event, _ in examples} - {event.url for _, event, _ in rows}
    items = []
    names = store.user_names("slack")
    from ..sources import plain_text
    from ..stories import info
    with CardRenderer(cfg) as cards:
        for post, event, container in rows:
            story = info(store, post.id)
            story['versions'] = [version for version in story['versions'] if version['id'] in visible_post_ids]
            story['sources'] = [source for source in story['sources'] if source['url'] not in example_urls]
            filters = _filter_metadata(event, container)
            if event.source == 'rss':
                event = replace(event, author_name=filters['filter_author_label'])
            image = cards.render(event, container, names)
            image_dark = cards.render(event, container, names, theme="dark")
            headline, summary, _ = _display_text(post, 'en')
            # A missing translation uses an explicit English pending card. This
            # presentation-only placeholder never becomes stored article copy.
            report_post = replace(post, translations={**post.translations,
                                  'en': {'headline': headline, 'summary': summary}})
            report_image = cards.render_report(event, container, report_post, 'en')
            report_image_dark = cards.render_report(event, container, report_post, 'en', theme="dark")
            original = to_plain(event.text, names) if event.source == "slack" else plain_text(event)
            source_path = f"sources/{filters['filter_source']}/"
            source_label = ('#' if event.source == 'slack' else '') + (container.name if container else event.container_id)
            story_tags = hashtags.for_story(event, container, original)
            items.append({
                "post": post, "event": event, "container": container, **filters,
                "author_avatar": _author_avatar(event, cfg),
                "channel": container.name if container else event.container_id,
                "source_label": source_label,
                "source_url": _safe_url(event.url),
                "story": story,
                "content_warning": event.meta.get('content_warning', ''),
                "published_local": _fmt_local(post.published_at),
                "published_rfc822": _fmt_rfc822(post.published_at),
                "event_local": event_date_text(event),
                "event_iso": event_date(event).isoformat(),
                "day": datetime.fromtimestamp(post.published_at, TAIPEI).strftime("%Y-%m-%d"),
                "image": image.relative_to(cfg.site_dir).as_posix(), "image_size": _asset_size(image),
                "original_image": image.relative_to(cfg.site_dir).as_posix(),
                "original_image_dark": image_dark.relative_to(cfg.site_dir).as_posix(),
                "report_image_dark": report_image_dark.relative_to(cfg.site_dir).as_posix(),
                "report_image": report_image.relative_to(cfg.site_dir).as_posix(),
                "report_image_size": _asset_size(report_image),
                "original": original,
                "topic_ids": classify_topics(post.headline, post.summary, original),
                "source_path": source_path,
                "hashtags": story_tags,
                "search_text": _search_text(post, event, source_label, story_tags),
                "evidence": [url for url in event.meta.get('evidence', []) if isinstance(url, str) and _safe_url(url)],
                "complete_languages": _complete_languages(post),
            })
    now = datetime.now(timezone.utc).timestamp()
    health = json.loads(store.get_kv('collector_health', '{}'))
    last_healthy_at = health.get('last_healthy_at')
    collection_complete = bool(health.get('healthy') and last_healthy_at
                               and 0 <= now - last_healthy_at <= 9000)
    ctx = {"cfg": cfg, "languages": LANGUAGES, "page_name": page_name,
           "generated_local": _fmt_local(now), "generated_rfc822": _fmt_rfc822(now),
           "event_count": store.event_count(), "post_count": len(rows),
           "branding": _branding(cfg),
           "last_healthy": _fmt_local(last_healthy_at) if last_healthy_at else None,
           "collection_complete": collection_complete}
    template = env.get_template("index.html")

    def render_page(language: str, page_items: list[dict], relative_path: str, prefix: str, title: str = "", detail=False, tag=None):
        timeline = bool(prefix and not detail)
        if timeline:
            page_items = [{**item, 'day': item['event_local'][:10]} for item in
                          sorted(page_items, key=lambda item: (item['event_local'][:10], item['event'].ts,
                                                              item['post'].id), reverse=True)]
        days = {}
        for item in page_items:
            days.setdefault(item["day"], []).append(item)
        canonical = cfg.site_url.rstrip("/") + "/" + quote(relative_path, safe='/')
        # An incomplete story edition stays readable but is neither indexed nor
        # advertised; it joins hreflang/sitemap once its translation is stored.
        alternates = page_items[0]["complete_languages"] if detail else list(LANGUAGES)
        indexable = language in alternates
        context = {**ctx, "language": language, "copy": COPY[language], "items": page_items, "days": days,
                   "indexable": indexable, "alternates": alternates if indexable else [],
                   "prefix": prefix, "canonical": canonical, "page_title": title or COPY[language]["title"],
                   "description": page_items[0]["page_description"] if detail else COPY[language]["intro"],
                   "og_image": page_items[0]["image"] if detail else ctx["branding"].get("social", ""),
                   "detail": detail, "page_kind": "story" if detail else "tag" if tag else "source" if prefix else "home",
                   "tag": tag, "tag_path": hashtags.path, "timeline": timeline,
                   "popular_tags": sorted(tag_counts.items(), key=lambda pair: (-pair[1], pair[0]))[:20],
                   "feed": feed_name(language),
                   "stats": COPY[language]["stats"].format(events=ctx["event_count"], posts=ctx["post_count"])}
        _write(cfg.site_dir / relative_path, template.render(context))
        for alias in page_aliases(language):
            _write((cfg.site_dir / relative_path).with_name(alias), template.render(context))
        return context

    # Keep typography local: generation and reading never depend on a font CDN.
    font_source = Path(__file__).resolve().parents[2] / "assets" / "fonts"
    if font_source.is_dir():
        shutil.copytree(font_source, cfg.site_dir / "assets" / "fonts", dirs_exist_ok=True)
    for asset in ("style.css", "theme-transition.css", "enchantment.css", "language.css", "language.js", "theme.js",
                  "enchantment.js", "reading.js", "glass-motion.js", "image-viewer.js", "account.js", "account.css", "login.css", "entry-motion.js", "entry-motion.css", "ppt.js", "ppt.css"):
        _write(cfg.site_dir / asset, env.get_template(asset).render())
    ctx['style_version'] = hashlib.sha256((cfg.site_dir / 'style.css').read_bytes()).hexdigest()[:12]
    from ..presentation import TEAM, SOURCES
    _write(cfg.site_dir / 'ppt.html', env.get_template('ppt.html').render(
        **ctx, ppt_base=cfg.site_url.rstrip('/'), ppt_team=TEAM, ppt_sources=SOURCES,
    ))
    tag_counts = {}
    for item in items:
        for tag in item['hashtags']:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    root_outputs = []
    sitemap_paths = [page_name(language) for language in LANGUAGES]
    visible_posts = {item['post'].id: item['post'] for item in items}
    for language in LANGUAGES:
        localized = []
        for item in items:
            headline, summary, translated = _display_text(item["post"], language)
            newer = [version for version in item['story']['versions']
                     if version['revision'] > item['story']['revision'] and version['id'] in visible_posts]
            latest = max(newer, key=lambda version: version['revision']) if newer else None
            latest_path = f"posts/{latest['id']}/{page_name(language)}" if latest else None
            latest_summary = _display_text(visible_posts[latest['id']], language)[1] if latest else None
            localized.append({**item, "headline": headline, "summary": summary, "translated": translated,
                              "image": item['report_image'] if language == 'en' else item['original_image'],
                              "image_dark": item['report_image_dark'] if language == 'en' else item['original_image_dark'],
                              "image_size": item['report_image_size'] if language == 'en' else item['image_size'],
                              "latest_path": latest_path,
                              "filter_topics": localized_topics(item["topic_ids"], language),
                              "page_description": COPY[language]['superseded'] + ' ' + latest_summary if latest else summary,
                              "story_path": f"posts/{item['post'].id}/{page_name(language)}"})
        sources = {}
        tagged = {}
        for item in localized:
            title = COPY[language]['previous_report'] + ' · ' + item['headline'] if item['latest_path'] else item['headline']
            render_page(language, [item], item["story_path"], "../../", title, detail=True)
            # Superseded revisions stay readable; the sitemap lists the latest one.
            if language in item['complete_languages'] and not item['latest_path']:
                sitemap_paths.append(item["story_path"])
            sources.setdefault(item["source_path"], []).append(item)
            for tag in item['hashtags']:
                tagged.setdefault(tag, []).append(item)
        for source_path, source_items in sources.items():
            # Match the localized source name the cards link with.
            container = source_items[0]["container"]
            source_title = (COPY[language]["community_submissions"] if container and container.source == "project"
                            else source_items[0]["source_label"])
            render_page(language, source_items, source_path + page_name(language), "../../", source_title)
        for tag, tag_items in tagged.items():
            render_page(language, tag_items, hashtags.path(tag) + page_name(language), '../../', '#' + tag, tag=tag)
        root_outputs.append((language, localized[:limit]))
    # Publish discovery pages after every linked story and asset exists.
    for language, localized in root_outputs:
        root_ctx = render_page(language, localized, page_name(language), "")
        _write(cfg.site_dir / feed_name(language), env.get_template("feed.xml").render(root_ctx))
        for alias in feed_aliases(language):
            _write(cfg.site_dir / alias, env.get_template("feed.xml").render(root_ctx))
        for row in store.conn.execute('SELECT post_id FROM retractions'):
            for filename in (page_name(language), *page_aliases(language)):
                _write(cfg.site_dir / 'posts' / str(row['post_id']) / filename,
                       env.get_template('withdrawn.html').render(language=language,copy=COPY[language],languages=LANGUAGES,page_name=page_name,branding=ctx['branding'],cfg=cfg))
    # No stored time reliably covers later translation backfills, so omit lastmod.
    base_url = cfg.site_url.rstrip("/") + "/"
    _write(cfg.site_dir / 'sitemap.xml', env.get_template('sitemap.xml').render(
        urls=[base_url + quote(path, safe='/') for path in sitemap_paths]))
    _write(cfg.site_dir / 'robots.txt', env.get_template('robots.txt').render(sitemap=base_url + 'sitemap.xml'))
    keep={Path(item[key]).name for item in items for key in ('original_image', 'report_image', 'original_image_dark', 'report_image_dark')}
    keep.update(Path(item['author_avatar']).name for item in items if item['author_avatar'])
    runtime = services.get()
    if runtime is not None and hasattr(runtime, 'retain_cards'):
        runtime.retain_cards(keep)
    for path in (cfg.site_dir/'cards').glob('*.png'):
        if path.name not in keep: path.unlink()
    log.info("site written to %s (%d posts, four languages)", cfg.site_dir, len(items))
    return cfg.site_dir


class _StagingConfig:
    def __init__(self,cfg,path):
        self._cfg=cfg
        self.site_dir=path
    def __getattr__(self,name):
        return getattr(self._cfg,name)
    def ensure_dirs(self):
        self.site_dir.mkdir(parents=True,exist_ok=True)


def _lstat_if_present(path):
    # Path.exists() and is_symlink() suppress all OSErrors on Python 3.14.
    # An unreadable entry may still be serving a generation.
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _symlink_target(path):
    entry = _lstat_if_present(path)
    if entry is not None and stat.S_ISLNK(entry.st_mode):
        return path.readlink()
    return None


def _restore_legacy(site_dir, legacy):
    if legacy is None:
        return
    path, original = legacy
    moved = _lstat_if_present(path)
    if moved is not None and stat.S_ISDIR(moved.st_mode) and os.path.samestat(original, moved):
        # Another CLI may have called ensure_dirs(). POSIX rename replaces an
        # empty directory atomically and refuses a nonempty one or a symlink.
        try:
            path.rename(site_dir)
        except NotADirectoryError:
            # A link or file occupies the entry, even if the probe failed.
            pass


def _recover_generation(site_dir, staged, pointer, legacy):
    try:
        # An interrupt can arrive after replace succeeded. If the probe fails,
        # skip both deletions but still try to restore the old directory.
        target = staged.relative_to(site_dir.parent)
        current = _symlink_target(site_dir) if pointer is not None else None
        if current is not None:
            legacy = None  # Never restore over a known link.
            if current == target:
                return

        # Reclaim the failed build's space before moving a legacy directory back.
        try:
            shutil.rmtree(staged, ignore_errors=True)
        finally:
            if pointer is not None and _symlink_target(pointer) == target:
                pointer.unlink()
    finally:
        _restore_legacy(site_dir, legacy)


def build(store: Store, cfg: Config, limit: int = 300) -> Path:
    """Publish a complete generation via relative symlink; mount data parent in Docker."""
    if services.get() is not None:
        services.get().hydrate_assets(cfg)
    cfg.data_dir.mkdir(parents=True,exist_ok=True)
    releases=cfg.data_dir/'.site-releases'
    releases.mkdir(exist_ok=True)
    with (cfg.data_dir/'site-build.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        staged=releases/uuid.uuid4().hex
        runtime = services.get()
        native = runtime is not None and hasattr(runtime, 'begin_site_generation')
        pointer = legacy = None
        staged.mkdir()
        try:
            if native:
                runtime.begin_site_generation(staged)
            if not native and (cfg.site_dir/'cards').exists():
                shutil.copytree(cfg.site_dir/'cards',staged/'cards',copy_function=shutil.copy2 if services.get() else os.link)
            _build(store,_StagingConfig(cfg,staged),limit)
            pointer=cfg.data_dir/('.site-'+uuid.uuid4().hex)
            pointer.symlink_to(staged.relative_to(cfg.data_dir),target_is_directory=True)
            current = _lstat_if_present(cfg.site_dir)
            if current is not None and not stat.S_ISLNK(current.st_mode):
                destination = releases / ('legacy-' + uuid.uuid4().hex)
                legacy = destination, current
                cfg.site_dir.rename(destination)
            pointer.replace(cfg.site_dir)
        except BaseException as failure:
            try:
                try:
                    if native:
                        runtime.abort_site_generation()
                finally:
                    _recover_generation(cfg.site_dir, staged, pointer, legacy)
            except (Exception, KeyboardInterrupt) as cleanup_error:
                message = f"Site generation recovery failed ({type(cleanup_error).__name__})"
                log.error(message)
                if failure.__cause__ is None and failure.__context__ is None:
                    raise failure from cleanup_error
                if hasattr(failure, "add_note"):
                    failure.add_note(message)
            raise
        # Withdrawals purge every older generation so old private assets cannot linger.
        old=sorted((p for p in releases.iterdir() if p!=staged),key=lambda p:p.stat().st_mtime,reverse=True)
        retained=0 if services.get() or store.conn.execute('SELECT 1 FROM retractions LIMIT 1').fetchone() else 1
        for path in old[retained:]: shutil.rmtree(path)
    if services.get() is not None:
        services.get().publish_site(cfg)
    return cfg.site_dir
