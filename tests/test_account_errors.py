"""Error pages and form errors speak the reader's language and lead somewhere."""
import ast
from pathlib import Path

from bs4 import BeautifulSoup
import pytest

from rep0rter import web as web_module
from rep0rter.account_errors import PAGE_COPY, explain
from rep0rter.i18n import LANGUAGES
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
    response = client.post('/submit?lang=ja', data=post_form(client, csrf='stale'))
    page = BeautifulSoup(response.text, 'html.parser')
    assert response.status_code == 400 and page.h1.text == PAGE_COPY['ja']['expired'][0]
    assert page.select_one('.button-primary')['href'] == '/submit?lang=ja'
    assert page.select_one('[data-draft-safe]')['data-draft-kept'] == '/submit'
    assert response.headers['Cache-Control'] == 'no-store'


def test_another_owners_project_is_missing_but_still_shows_who_is_signed_in(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    response = client.get('/projects/unknown?lang=ko')
    page = BeautifulSoup(response.text, 'html.parser')
    assert response.status_code == 404 and page.select_one('.sign-in-link[data-signed-in]')
    assert page.select_one('.button-primary')['href'] == '/projects?lang=ko'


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


def test_only_a_refused_submission_marks_its_draft_as_unpublished(web):
    client = web[0].test_client()
    refused = client.post('/write', data=fields(client.get('/write')))
    assert refused.status_code == 401 and 'data-draft-safe' in refused.text
    assert 'data-draft-safe' not in client.get('/write').text
    assert 'data-draft-safe' not in client.get('/auth/sign-in?destination=/write').text


def test_community_source_page_uses_the_name_its_cards_link_with(web, monkeypatch):
    client, _ = login(web, monkeypatch)
    assert client.post('/submit', data=post_form(client)).status_code == 303
    home = BeautifulSoup(client.get('/index.ja.html').text, 'html.parser')
    link = home.select_one('.story-card .channel')
    page = BeautifulSoup(client.get('/' + link['href']).text, 'html.parser')
    assert page.h1.text == link.text.strip() == 'コミュニティからの投稿'
