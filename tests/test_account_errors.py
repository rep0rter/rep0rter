"""Error pages and form errors speak the reader's language and lead somewhere."""
import ast
from pathlib import Path

from bs4 import BeautifulSoup
import pytest

from rep0rter import web as web_module
from rep0rter.account_copy import ACCOUNT_COPY
from rep0rter.account_errors import PAGE_COPY, explain
from rep0rter.i18n import LANGUAGES
from rep0rter.publishers import site
from rep0rter.store import Store
from test_project_web import fields, login, post_form, web  # noqa: F401  (fixture)

PACKAGE = Path(web_module.__file__).parent
EDITIONS = [language for language in LANGUAGES if language != 'en']


def raised_messages():
    """Every fixed message a form can show, read from the code that raises it."""
    messages = {'Skipped 3 malformed source entries. Valid updates were still checked.',
                'Could not read this source. Check the public repository or RSS 2.0 URL; the next scheduled check will retry.',
                'Headline is required and must be at most 160 characters.',
                'Project name must be at most 160 characters.',
                'The summary template must contain 1–3000 characters.'}
    for name in ('community.py', 'projects.py', 'project_automation.py', 'hashtags.py', 'web.py'):
        for node in ast.walk(ast.parse((PACKAGE / name).read_text(encoding='utf-8'))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
            values = node.args[:1] if called == 'SubmissionError' or (called == 'ValueError' and name == 'hashtags.py') else []
            values += [keyword.value for keyword in node.keywords if keyword.arg == 'error']
            messages.update(value.value for value in values if isinstance(value, ast.Constant) and isinstance(value.value, str))
    return sorted(messages)


@pytest.mark.parametrize('message', raised_messages())
def test_every_form_error_is_translated(message):
    assert explain(message, 'en').text == message
    texts = {explain(message, language).text for language in EDITIONS}
    assert len(texts) == len(EDITIONS) and message not in texts
    assert not any('{' in text for text in texts)


def test_error_messages_cover_the_code_and_unknown_ones_stay_visible():
    assert len(raised_messages()) > 25
    assert explain('Something new.', 'ja') == ('Something new.', '')
    assert explain('Headline is required and must be at most 160 characters.', 'zh-TW').field == 'title'
    assert explain('Project name must be at most 160 characters.', 'ko').field == 'project_name'


@pytest.mark.parametrize('language', LANGUAGES)
def test_missing_pages_explain_themselves_in_every_edition(web, language):
    client = web[0].test_client()
    response = client.get('/posts/424242/index.html' if language == 'en' else f'/posts/424242/index.{language}.html')
    page = BeautifulSoup(response.text, 'html.parser')
    assert response.status_code == 404 and page.html['lang'] == language
    assert page.h1.text == PAGE_COPY[language]['missing'][0]
    assert page.select_one('.login-actions a')['href'] == ('/' if language == 'en' else f'/index.{language}.html')
    assert page.select_one('meta[name=robots]')['content'] == 'noindex'
    assert 'Set-Cookie' not in response.headers


def test_missing_page_links_stay_on_this_site_and_assets_stay_small(web):
    client = web[0].test_client()
    page = BeautifulSoup(client.get('//evil.test/%22%3E%3Cscript%3E').text, 'html.parser')
    links = [link['href'] for link in page.select('a[data-language]')]
    assert links and all(link.startswith('/') and not link.startswith('//') for link in links)
    assert not page.select('script:not([src])')
    assert len(client.get('/cards/missing.png').data) < 400
    assert client.post('/no-such-page').headers['Allow']


def test_expired_form_says_nothing_was_published_and_reopens_it(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    response = client.post('/submit?lang=ko', data=post_form(client, csrf='stale', ui_language='ja'))
    page = BeautifulSoup(response.text, 'html.parser')
    assert response.status_code == 400 and page.h1.text == PAGE_COPY['ja']['expired'][0]
    assert page.select_one('.button-primary')['href'] == '/submit?lang=ja'
    assert page.select_one('[data-draft-kept]')['data-draft-kept'] == '/submit'
    assert response.headers['Cache-Control'] == 'no-store'


def test_another_owners_project_is_missing_but_still_shows_who_is_signed_in(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    response = client.get('/projects/unknown?lang=ko')
    page = BeautifulSoup(response.text, 'html.parser')
    assert response.status_code == 404 and page.select_one('.sign-in-link[data-signed-in]')
    assert page.select_one('.button-primary')['href'] == '/projects?lang=ko'
    assert page.select_one('.login-intro').text == PAGE_COPY['ko']['missing_project'][1]


def test_oversized_form_has_a_page_instead_of_a_second_failure(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    response = client.post('/submit', data=post_form(client, description='x' * 200_000))
    assert response.status_code == 413
    assert BeautifulSoup(response.text, 'html.parser').h1.text == PAGE_COPY['en']['too_large'][0]


def test_unexpected_failure_shows_no_internals(web, monkeypatch):
    app = web[0]
    app.testing = False
    app.config['PROPAGATE_EXCEPTIONS'] = False
    monkeypatch.setattr(web_module, 'send_from_directory', lambda *args: 1 / 0)
    response = app.test_client().get('/?lang=ko')
    assert response.status_code == 500 and 'ZeroDivision' not in response.text
    assert BeautifulSoup(response.text, 'html.parser').h1.text == PAGE_COPY['ko']['failed'][0]


def test_form_errors_name_their_field_in_the_chosen_language(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    response = client.post('/submit', data=post_form(client, url='ftp://example.test', ui_language='zh-TW'))
    notice = BeautifulSoup(response.text, 'html.parser').select_one('.form-notice[role=alert]')
    assert response.status_code == 400 and notice['data-error-field'] == 'url'
    assert '公開專案網址' in notice.text and 'Enter a valid' not in response.text


def body(response):
    return BeautifulSoup(response.text, 'html.parser').body


def story_form(client, **changes):
    values = dict(fields(client.get('/write')), title='Tool library opens', description='Forty tools to borrow.',
                  author='Maintainer', owner_confirmed='yes')
    return dict(values, **changes)


@pytest.mark.parametrize('path, make', [('/write', story_form), ('/submit', post_form)])
def test_only_text_that_was_not_saved_is_safe_to_offer_again(web, monkeypatch, path, make):
    client, _ = login(web, monkeypatch)
    unsent = make(client)
    broken = {'url': 'ftp://example.test'} if path == '/submit' else {'evidence': 'not a link'}
    assert body(client.post(path, data=dict(unsent, **broken)))['data-draft-state'] == 'unpublished'
    assert body(client.post(path, data=dict(unsent, csrf='stale')))['data-draft-state'] == 'unpublished'
    assert 'data-draft-state' not in body(client.post(path, data=dict(unsent, submission_token='forged'))).attrs
    assert 'data-draft-state' not in body(client.get(path)).attrs

    # Saved, but the feed could not refresh: every later answer to this form must say so.
    monkeypatch.setattr(site, 'build', lambda *args: 1 / 0)
    saved = client.post(path, data=unsent)
    assert saved.status_code == 503 and body(saved)['data-draft-state'] == 'published'
    assert body(client.post(path, data=dict(unsent, **broken)))['data-draft-state'] == 'published'
    if path == '/write':
        assert body(client.post(path, data=dict(unsent, action='preview')))['data-draft-state'] == 'published'
    expired = client.post(path, data=dict(unsent, csrf='stale', ui_language='ja'))
    page = BeautifulSoup(expired.text, 'html.parser')
    assert expired.status_code == 400 and page.body['data-draft-state'] == 'published'
    assert page.h1.text == PAGE_COPY['ja']['saved'][0] and not page.select('[data-draft-kept]')
    signed_out = web[0].test_client().post(path, data=unsent)
    assert signed_out.status_code == 401 and body(signed_out)['data-draft-state'] == 'published'
    assert PAGE_COPY['en']['saved'][0] in signed_out.text and 'before p' not in signed_out.text
    # Someone else's token is not described as this person's own saved post.
    other, _ = login(web, monkeypatch, claims={'sub': 'someone-else'})
    foreign = other.post(path, data=dict(unsent, csrf=fields(other.get(path))['csrf']))
    assert foreign.status_code == 403 and body(foreign)['data-draft-state'] == 'published'
    assert BeautifulSoup(foreign.text, 'html.parser').h1.text == PAGE_COPY['en']['expired'][0]
    with Store(web[1].db_path) as store:
        assert store.conn.execute('SELECT COUNT(*) FROM posts').fetchone()[0] == 1


def test_signed_out_submission_is_kept_for_its_own_account_only(web, monkeypatch):
    first, _ = login(web, monkeypatch)
    form = story_form(first)
    refused = web[0].test_client().post('/write', data=form)
    assert refused.status_code == 401 and body(refused)['data-draft-state'] == 'unpublished'
    owner = body(first.get('/write'))['data-draft-owner']
    assert owner == body(first.get('/submit'))['data-draft-owner']
    with Store(web[1].db_path) as store:
        assert owner not in store.conn.execute('SELECT id FROM project_accounts').fetchone()[0]
    second, _ = login(web, monkeypatch, claims={'sub': 'someone-else'})
    assert body(second.get('/write'))['data-draft-owner'] != owner


def test_reads_refused_by_the_protocol_do_not_talk_about_publishing(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    client.post('/submit', data=post_form(client))
    response = client.get('/', headers={'Range': 'bytes=99999999-'})
    assert response.status_code == 416 and 'published' not in response.text


def test_error_names_the_field_as_the_form_labels_it():
    for language in EDITIONS:
        message = explain('Evidence links must be public http:// or https:// URLs without credentials.', language).text
        assert ACCOUNT_COPY[language]['evidence'] in message


def test_community_source_page_uses_the_name_its_cards_link_with(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    assert client.post('/submit', data=post_form(client)).status_code == 303
    home = BeautifulSoup(client.get('/index.ja.html').text, 'html.parser')
    link = home.select_one('.story-card .channel')
    page = BeautifulSoup(client.get('/' + link['href']).text, 'html.parser')
    assert page.h1.text == link.text.strip() == 'コミュニティからの投稿'
