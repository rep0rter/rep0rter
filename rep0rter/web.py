"""Google login and owner submission UI alongside the generated static feed."""
from __future__ import annotations

from datetime import timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import re
import secrets
import time
from urllib.parse import quote, unquote, urlencode, urlsplit
import uuid

from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.flask_client import OAuth
from flask import Flask, abort, g, redirect, render_template, request, session, url_for, send_from_directory
from itsdangerous import BadSignature, URLSafeTimedSerializer
from joserfc.errors import JoseError as JOSEValidationError
from requests import RequestException
from werkzeug.exceptions import HTTPException

from .config import Config, load_config
from .i18n import COPY, LANGUAGES, page_name
from .account_copy import ACCOUNT_COPY
from .account_errors import PAGE_COPY, explain
from . import community, hashtags, projects, project_automation
from .publishers import site
from .store import Store

SESSION_SECONDS = 12 * 3600
# Reader pages put these short codes in their addresses.
PUBLIC_LANGUAGE_CODES = {'ZH': 'zh-TW', 'EN': 'en', 'JA': 'ja', 'KO': 'ko'}
SUBMISSION_SALTS = {'/write': 'story-submission', '/submit': 'project-submission'}
SAVED_NOT_REFRESHED = {
    '/write': 'Your story is saved, but the feed could not refresh yet. '
              'Retry publishing to refresh it, or wait for the next scheduled update.',
    '/submit': 'Your project is saved, but the feed could not refresh yet. '
               'Retry publishing to refresh it, or wait for the next scheduled update.',
}


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def create_app(cfg: Config | None = None) -> Flask:
    cfg = cfg or load_config()
    app = Flask(__name__, static_folder=None)
    origin = urlsplit(cfg.site_url)
    if cfg.google_login_enabled:
        if len(cfg.web_secret_key) < 32:
            raise ValueError('REP0RTER_WEB_SECRET_KEY must contain at least 32 random characters.')
        if (origin.scheme not in ('http', 'https') or not origin.hostname or origin.username or origin.password
                or origin.query or origin.fragment or origin.path not in ('', '/')
                or (origin.scheme == 'http' and origin.hostname not in ('localhost', '127.0.0.1', '::1'))):
            raise ValueError('Google login requires REP0RTER_SITE_URL to be an HTTPS origin (HTTP localhost is allowed).')
    app.config.update(
        SECRET_KEY=cfg.web_secret_key,
        SESSION_COOKIE_NAME='rep0rter_session',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=origin.scheme == 'https',
        SESSION_COOKIE_SAMESITE='Lax',
        PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_SECONDS),
        SESSION_REFRESH_EACH_REQUEST=False,
        MAX_CONTENT_LENGTH=128 * 1024,
        MAX_FORM_MEMORY_SIZE=128 * 1024,
        MAX_FORM_PARTS=20,
    )
    oauth = OAuth(app)
    google = oauth.register(
        name='google', client_id=cfg.google_client_id, client_secret=cfg.google_client_secret,
        server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid profile email', 'code_challenge_method': 'S256', 'timeout': 15},
    )

    def store() -> Store:
        if 'store' not in g:
            g.store = Store(cfg.db_path)
        return g.store

    @app.teardown_appcontext
    def close_store(error=None):
        db = g.pop('store', None)
        if db is not None:
            db.close()

    def account():
        token = session.get('login_token')
        if not token:
            return None
        return store().conn.execute(
            '''SELECT a.* FROM project_accounts a JOIN project_sessions s ON a.id=s.account_id
               WHERE s.token_hash=? AND s.expires_at>?''', (_hash(token), time.time())
        ).fetchone()

    def csrf_token():
        if 'csrf' not in session:
            session['csrf'] = secrets.token_urlsafe(32)
        return session['csrf']

    def check_csrf():
        expected = session.get('csrf', '')
        supplied = request.form.get('csrf', '')
        if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
            abort(400, 'Your form expired. Reload the page and try again.')

    def revoke_session():
        if session.get('login_token'):
            db = store()
            with db.conn:
                db.conn.execute('DELETE FROM project_sessions WHERE token_hash=?', (_hash(session['login_token']),))

    def ui_language():
        if 'error_language' in g:
            return g.error_language
        value = request.values.get('ui_language') or request.args.get('lang') or session.get('ui_language', 'en')
        value = PUBLIC_LANGUAGE_CODES.get(value, value)
        return value if value in LANGUAGES else 'en'

    def reader_return(value):
        # Only reader pages, never an external URL or an auth/action endpoint.
        if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 32 for c in value) or '\\' in value:
            return '/'
        try:
            parsed = urlsplit(value)
        except ValueError:
            return '/'
        path = unquote(parsed.path)
        if parsed.scheme or parsed.netloc or '%' in path or not re.fullmatch(
            r'/(?:(?:posts|tags|sources)/[^/%\\?#]+/)?(?:index(?:\.(?:zh-TW|ja|ko))?\.html)?', path
        ):
            return '/'
        parts = path.split('/')
        if len(parts) > 2:
            try:
                if parts[1] == 'tags':
                    if hashtags.normalize(parts[2]) != parts[2]:
                        return '/'
                elif not re.fullmatch(r'[\w-]+', parts[2]):
                    return '/'
            except ValueError:
                return '/'
        return value

    branding = site.branding_paths()

    def account_page_name(language):
        # Never replay OAuth codes or one-time callback arguments on a language change.
        path = request.path if request.path in ('/write', '/submit', '/projects') or request.path.startswith('/projects/') else '/auth/sign-in'
        args = {key: request.args[key] for key in ('tag', 'destination', 'return_to') if key in request.args}
        if path == '/auth/sign-in':
            args.setdefault('destination', session.get('login_destination', '/auth/return'))
            args.setdefault('return_to', reader_return(session.get('reader_return', '/')))
            if session.get('login_tag'):
                args.setdefault('tag', session['login_tag'])
        args['lang'] = language
        return path + '?' + urlencode(args)

    @app.context_processor
    def account_ui():
        language = ui_language()
        # A missing page must not hand every crawler a session cookie.
        if cfg.google_login_enabled and 'error_language' not in g:
            session['ui_language'] = language
        return {'copy': COPY[language], 'account_language': language,
                'account_copy': ACCOUNT_COPY[language], 'languages': LANGUAGES,
                'account_page_name': account_page_name, 'branding': branding,
                'error_copy': PAGE_COPY[language], 'explain': lambda error: explain(error, language)}


    def sign_in_page(*, error=None, status=200, destination='/auth/return', values=None, draft=None):
        language = ui_language()
        return render_template(
            '_login_card.html' if request.args.get('fragment') == '1' else 'login.html',
            cfg=cfg, copy=COPY[language], account_language=language,
            ui_language=language, owner=account() if cfg.google_login_enabled else None,
            csrf=csrf_token() if cfg.google_login_enabled else '', error=error,
            destination=destination, return_to=reader_return(request.values.get('return_to', session.get('reader_return', '/'))),
            login_tag=(values or {}).get('hashtags', session.get('login_tag', '')), **(draft or {}),
        ), status

    @app.get('/auth/sign-in')
    def sign_in():
        destination = request.args.get('destination', '/auth/return')
        if destination not in ('/write', '/submit', '/projects'):
            destination = '/auth/return'
        values = {}
        if destination == '/write':
            try:
                values['hashtags'] = hashtags.normalize(request.args.get('tag', ''))
            except ValueError:
                pass
        if cfg.google_login_enabled and account() and destination != '/auth/return':
            query = {'lang': ui_language()}
            if values.get('hashtags'):
                query['tag'] = values['hashtags']
            target = destination + '?' + urlencode(query)
            if request.args.get('fragment') == '1':
                return {'destination': target}
            return redirect(target, code=303)
        return sign_in_page(destination=destination, values=values, status=200 if cfg.google_login_enabled else 503)

    def owner_tag(account_id):
        # Lets a tab tell accounts apart without learning an account id.
        return hmac.new(cfg.web_secret_key.encode(), f'draft:{account_id}'.encode(), hashlib.sha256).hexdigest()[:24]

    def submission_token(path, account_id, submission_id):
        return URLSafeTimedSerializer(cfg.web_secret_key, salt=SUBMISSION_SALTS[path]).dumps(
            {'account': account_id, 'id': submission_id})

    def submission_tag(submission_id):
        # Ties a page's answer to the text it was about; it cannot be used to publish.
        return hmac.new(cfg.web_secret_key.encode(), f'submission:{submission_id}'.encode(), hashlib.sha256).hexdigest()[:24]

    def submission_token_tag(path, token):
        try:
            return submission_tag(URLSafeTimedSerializer(cfg.web_secret_key, salt=SUBMISSION_SALTS[path]).loads(token)['id'])
        except (BadSignature, KeyError, TypeError):
            return ''

    def saved_submission(submission_id):
        return store().conn.execute('SELECT account_id, post_id FROM project_submissions WHERE event_id=?',
                                    (f'project:{submission_id}',)).fetchone()

    def draft_reference(path, account_id, submission_id):
        # Names one submission so it can be checked again later. It cannot sign in or publish.
        return URLSafeTimedSerializer(cfg.web_secret_key, salt='draft-reference').dumps(
            {'form': path, 'owner': owner_tag(account_id), 'id': submission_id})

    def referenced_submission(reference, path, owner):
        """The submission id a reference names, only for the form and account it was made for."""
        try:
            value = URLSafeTimedSerializer(cfg.web_secret_key, salt='draft-reference').loads(
                reference, max_age=SESSION_SECONDS)
            if value['form'] == path and hmac.compare_digest(value['owner'], owner_tag(owner['id'])):
                return value['id']
        except (BadSignature, KeyError, TypeError):
            pass
        return None

    def draft_context(owner):
        # Whether the text just sent is already saved, decided here from its signed id:
        # the browser may offer it again only when the answer is a certain "no".
        context = {'draft_owner': owner_tag(owner['id'])} if owner else {}
        if request.method == 'POST' and request.path in SUBMISSION_SALTS:
            try:
                # The age is ignored on purpose: an expired form may have been saved earlier.
                identity = URLSafeTimedSerializer(
                    cfg.web_secret_key, salt=SUBMISSION_SALTS[request.path],
                ).loads(request.form.get('submission_token', ''))
                if owner and identity['account'] != owner['id']:
                    # Someone else's form: nothing about it may be kept for this account.
                    context['draft_state'] = 'foreign'
                    return context
                saved = saved_submission(identity['id'])
                context.update(
                    draft_state='published' if saved else 'unpublished', draft_saved=bool(saved),
                    draft_for=owner_tag(identity['account']), draft_id=submission_tag(identity['id']),
                    draft_ref=draft_reference(request.path, identity['account'], identity['id']),
                )
            except (BadSignature, KeyError, TypeError, HTTPException, sqlite3.Error):
                pass  # Unknown: the browser never offers the text again.
        return context

    def form_page(*, error=None, status=200, values=None, saved_post=None, story=False, preview=None):
        owner = account() if cfg.google_login_enabled else None
        if not owner:
            destination = '/write' if story else '/projects' if request.path.startswith('/projects') else '/submit'
            return sign_in_page(error=error, status=status, destination=destination, values=values,
                                draft=draft_context(None) if cfg.google_login_enabled else {})
        path = '/write' if story else '/submit'
        draft = draft_context(owner)
        # A signed, account-bound id makes resubmission safe across tabs,
        # request races, lost responses and failed site builds.
        token = request.form.get('submission_token') or submission_token(path, owner['id'], uuid.uuid4().hex)
        if request.method == 'GET' and request.args.get('saved'):
            # The "saved, but the feed could not refresh" page in another language.
            submission_id = referenced_submission(request.args['saved'], path, owner)
            saved = saved_submission(submission_id) if submission_id else None
            if saved and saved['account_id'] == owner['id']:
                error, saved_post = SAVED_NOT_REFRESHED[path], saved['post_id']
                token = submission_token(path, owner['id'], submission_id)
                draft.update(draft_state='published', draft_saved=True, draft_for=draft['draft_owner'],
                             draft_id=submission_tag(submission_id),
                             draft_ref=draft_reference(path, owner['id'], submission_id))
        return render_template(
            'write.html' if story else 'submit.html', cfg=cfg, owner=owner, error=error, values=values or {},
            languages=LANGUAGES, csrf=csrf_token() if cfg.google_login_enabled else '',
            submission_token=token, submission_tag=submission_token_tag(path, token),
            saved_post=saved_post, preview=preview, **draft,
        ), status

    @app.post('/auth/draft')
    def check_draft():
        """Before a kept draft is filled in: is that very submission still unsaved, and this account's?"""
        owner = account() if cfg.google_login_enabled else None
        if not owner:
            abort(401)
        check_csrf()
        path = request.form.get('form')
        submission_id = referenced_submission(request.form.get('reference', ''), path, owner) if path in SUBMISSION_SALTS else None
        if not submission_id:
            return {'state': 'refused'}
        if saved_submission(submission_id):
            return {'state': 'published'}
        # Keep the original id: if another tab publishes it meanwhile, it still becomes one post.
        return {'state': 'unpublished', 'submission_token': submission_token(path, owner['id'], submission_id)}

    def error_language(status):
        # A form keeps the language it was shown in. An oversized body cannot be read again.
        if request.method == 'POST' and status != 413:
            try:
                if request.form.get('ui_language') in LANGUAGES:
                    return request.form['ui_language']
            except HTTPException:
                pass
        edition = re.search(r'/index\.(zh-TW|ja|ko)\.html$', request.path)
        value = request.args.get('lang') or (edition[1] if edition else session.get('ui_language', 'en'))
        value = PUBLIC_LANGUAGE_CODES.get(value, value)
        return value if value in LANGUAGES else 'en'

    @app.errorhandler(HTTPException)
    def error_page(exc):
        status = exc.code or 500
        suffix = Path(request.path).suffix.lower()
        # Missing images, scripts and feeds keep their small plain response.
        if exc.response is not None or status < 400 or (suffix and suffix != '.html'):
            return exc
        # Protocol refusals of a read (such as an unsatisfiable Range) are not about publishing.
        if request.method != 'POST' and status < 500 and status not in (404, 405):
            return exc
        language = g.error_language = error_language(status)
        form = request.path if request.path in ('/write', '/submit') else ''
        account_path = bool(form) or request.path.startswith(('/auth/', '/projects'))
        kind = ('failed' if status >= 500 else 'missing' if status in (404, 405) else 'too_large' if status == 413
                else 'expired' if status in (400, 403) and account_path and request.method == 'POST' else 'refused')
        owner = account() if account_path and status < 500 and cfg.google_login_enabled else None
        draft = draft_context(owner) if kind == 'expired' and form else {}
        if draft.get('draft_saved'):
            kind = 'saved'
        if kind == 'missing' and request.path.startswith('/projects/'):
            kind = 'missing_project'
        texts = PAGE_COPY[language]
        query = '?' + urlencode({'lang': language})
        next_step = None
        if kind == 'expired':
            sign_in_step = request.path.startswith('/auth/')
            target = '/auth/sign-in' if sign_in_step else '/' + quote(request.path.lstrip('/'), safe='/')
            next_step = {'href': target + query, 'label': texts['sign_in_again' if sign_in_step else 'reopen']}
        elif status == 404 and request.path.startswith('/projects/'):
            next_step = {'href': '/projects' + query, 'label': COPY[language]['login_projects']}

        def same_page(lang):
            if account_path:
                return account_page_name(lang)
            # One leading slash: the path is echoed into a link and must stay on this site.
            return '/' + quote(request.path.lstrip('/'), safe='/') + '?' + urlencode({'lang': lang})

        page = render_template('error.html', cfg=cfg, page_copy={'title': texts[kind][0], 'body': texts[kind][1]},
                               next_step=next_step,
                               owner=owner, **draft,
                               home='/' + (page_name(language) if language != 'en' else ''),
                               draft_form=form if kind == 'expired' else '', account_page_name=same_page)
        # Keep protocol headers such as Allow and Retry-After.
        headers = [(key, value) for key, value in exc.get_headers() if key.lower() not in ('content-type', 'content-length')]
        return page, status, headers

    @app.after_request
    def security_headers(response):
        if request.path.startswith(('/auth/', '/submit', '/projects', '/write')):
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Referrer-Policy'] = 'no-referrer'
            response.headers['X-Content-Type-Options'] = 'nosniff'
            response.headers['X-Frame-Options'] = 'DENY'
            response.headers['Content-Security-Policy'] = (
                f"default-src 'self'; script-src {cfg.site_url.rstrip('/')}/theme.js {cfg.site_url.rstrip('/')}/account.js; style-src 'self'; "
                # Chromium applies form-action to the OAuth POST's redirect too.
                "img-src 'self'; form-action 'self' https://accounts.google.com; "
                "frame-ancestors 'none'; base-uri 'none'"
            )
        return response

    @app.get('/submit')
    def submit():
        return form_page(status=200 if cfg.google_login_enabled else 503)

    @app.route('/write', methods=['GET', 'POST'])
    def write_story():
        if not cfg.google_login_enabled:
            return form_page(story=True, status=503)
        if request.method == 'GET':
            values = {}
            try:
                tag = hashtags.normalize(request.args.get('tag', ''))
                values['hashtags'] = '#' + tag
            except ValueError:
                pass
            return form_page(story=True, values=values)
        owner = account()
        if owner is None:
            return form_page(story=True, error='Sign in with Google before publishing a story.', status=401)
        check_csrf()
        try:
            identity = URLSafeTimedSerializer(cfg.web_secret_key, salt='story-submission').loads(
                request.form.get('submission_token', ''), max_age=SESSION_SECONDS,
            )
            if identity['account'] != owner['id']:
                abort(403)
        except (BadSignature, KeyError, TypeError):
            abort(400, 'Your form expired. Reload the page and try again.')
        try:
            values = community.validate(request.form)
            if request.form.get('action') == 'preview':
                return form_page(story=True, values=request.form, preview=values)
            post_id = projects.publish(store(), owner['id'], identity['id'], values, story=True)
        except projects.SubmissionError as exc:
            return form_page(story=True, error=str(exc), status=exc.status, values=request.form)
        try:
            site.build(store(), cfg)
        except Exception:
            app.logger.error('Site build failed after saving community story %s', post_id)
            return form_page(story=True, error=SAVED_NOT_REFRESHED['/write'], status=503,
                             values=request.form, saved_post=post_id)
        return redirect(f'/posts/{post_id}/index.html', code=303)

    @app.post('/auth/google')
    def login():
        if not cfg.google_login_enabled:
            return form_page(status=503)
        check_csrf()
        destination = request.form.get('destination')
        # Only fixed local destinations can survive the OAuth round trip.
        destination = destination if destination in ('/write', '/submit', '/projects', '/auth/return') else '/projects'
        login_tag = request.form.get('tag', '') if destination == '/write' else ''
        language = ui_language()
        return_to = reader_return(request.form.get('return_to', '/'))
        revoke_session()
        session.clear()
        session['ui_language'] = language
        session['reader_return'] = return_to
        session['login_destination'] = destination
        if login_tag:
            try:
                session['login_tag'] = hashtags.normalize(login_tag)
            except ValueError:
                pass
        session.permanent = True
        try:
            # Fixed configuration prevents Host/forwarded-header redirect poisoning.
            return google.authorize_redirect(cfg.site_url.rstrip('/') + '/auth/google/callback',
                                             prompt='select_account')
        except (OAuthError, RequestException, ValueError):
            return sign_in_page(destination=destination, error='Google sign-in is temporarily unavailable. Please try again.', status=502)

    @app.get('/auth/google/callback')
    def callback():
        if not cfg.google_login_enabled:
            return form_page(status=503)
        try:
            state = session.get('_state_google_' + request.args.get('state', ''), {})
            if state.get('exp', 0) <= time.time() or not state.get('data', {}).get('nonce'):
                raise ValueError('Login request expired.')
            # Authlib validates state, signature, issuer, audience, expiry and nonce.
            token = google.authorize_access_token()
            info = token.get('userinfo') or {}
            subject = info.get('sub')
            if not isinstance(subject, str) or not subject or info.get('email_verified') is not True:
                raise ValueError('A verified Google account is required.')
        except (OAuthError, JOSEValidationError, RequestException, ValueError, KeyError):
            destination = session.get('login_destination', '/auth/return')
            language = session.get('ui_language', 'en')
            return_to = reader_return(session.get('reader_return', '/'))
            login_tag = session.get('login_tag', '')
            session.clear()
            session['ui_language'] = language
            session['reader_return'] = return_to
            session['login_destination'] = destination
            session['login_tag'] = login_tag
            return sign_in_page(destination=destination, error='Google sign-in was cancelled or could not be verified. Please try again.', status=400)
        db = store()
        now = time.time()
        login_token = secrets.token_urlsafe(32)
        # Email and Google tokens are never persisted or published.
        name = str(info.get('name') or 'Project owner')[:100]
        with db.conn:
            db.conn.execute(
                '''INSERT INTO project_accounts VALUES (?, ?, ?, ?)
                   ON CONFLICT(google_subject) DO UPDATE SET name=excluded.name''',
                (uuid.uuid4().hex, subject, name, now),
            )
            owner = db.conn.execute('SELECT id FROM project_accounts WHERE google_subject=?', (subject,)).fetchone()
            db.conn.execute('DELETE FROM project_sessions WHERE expires_at<=?', (now,))
            db.conn.execute('INSERT INTO project_sessions VALUES (?, ?, ?)',
                            (_hash(login_token), owner['id'], now + SESSION_SECONDS))
        destination = session.get('login_destination', '/projects')
        login_tag = session.get('login_tag')
        return_to = reader_return(session.get('reader_return', '/'))
        language = session.get('ui_language', 'en')
        session.clear()
        session.permanent = True
        session['login_token'] = login_token
        session['ui_language'] = language
        if destination == '/auth/return':
            return redirect(return_to, code=303)
        if destination == '/write':
            return redirect(url_for('write_story', **({'tag': login_tag} if login_tag else {})), code=303)
        return redirect(destination if destination in ('/submit', '/projects') else '/projects', code=303)

    @app.post('/auth/logout')
    def logout():
        language = ui_language()
        target = reader_return(request.form['return_to']) if 'return_to' in request.form else url_for('submit', lang=language)
        if not cfg.google_login_enabled:
            return redirect(target, code=303)
        check_csrf()
        revoke_session()
        session.clear()
        return redirect(target, code=303)

    @app.post('/submit')
    def publish():
        if not cfg.google_login_enabled:
            return form_page(status=503)
        owner = account()
        if owner is None:
            return form_page(error='Sign in with Google before posting your project.', status=401)
        check_csrf()
        try:
            identity = URLSafeTimedSerializer(cfg.web_secret_key, salt='project-submission').loads(
                request.form.get('submission_token', ''), max_age=SESSION_SECONDS,
            )
            if identity['account'] != owner['id']:
                abort(403)
        except (BadSignature, KeyError, TypeError):
            abort(400, 'Your form expired. Reload the page and try again.')
        try:
            values = projects.validate(request.form)
            post_id = projects.publish(store(), owner['id'], identity['id'], values)
        except projects.SubmissionError as exc:
            return form_page(error=str(exc), status=exc.status, values=request.form)
        try:
            site.build(store(), cfg)
        except Exception:
            # The post is already durable. A retry rebuilds without inserting again.
            app.logger.error('Site build failed after saving project post %s', post_id)
            return form_page(error=SAVED_NOT_REFRESHED['/submit'], status=503,
                             values=request.form, saved_post=post_id)
        return redirect(f'/posts/{post_id}/{page_name(values["language"])}', code=303)

    @app.get('/healthz')
    def health():
        if os.environ.get('REP0RTER_HOST_ROOT'):
            ready = cfg.db_path.is_file() and (cfg.site_dir / 'index.html').is_file()
            latest = None
            collection = {}
            if ready:
                try:
                    from .operations import readonly
                    with readonly(cfg.db_path) as connection:
                        row = connection.execute('SELECT started_at,finished_at,error FROM runs ORDER BY id DESC LIMIT 1').fetchone()
                        latest = dict(row) if row else None
                        value = connection.execute("SELECT value FROM kv WHERE key='collector_health'").fetchone()
                        collection = json.loads(value[0]) if value else {}
                except (OSError, sqlite3.Error, ValueError):
                    ready = False
            error = latest.get('error') if latest else None
            return {'ready': ready, 'runtime': 'sky-server',
                    'source_commit': os.environ.get('REP0RTER_SOURCE_COMMIT'),
                    'ai_model': cfg.ai_model, 'scheduler': 'systemd',
                    'scheduled': (Path(os.environ['REP0RTER_HOST_ROOT']) / 'reporting-enabled').is_file(),
                    'last_started': latest['started_at'] if latest else None,
                    'last_finished': latest['finished_at'] if latest else None,
                    'last_error': ('Collection incomplete' if error.startswith('degraded collection:') else 'Reporting failed') if error else '',
                    'collection_healthy': bool(collection.get('healthy')),
                    'google_login_enabled': cfg.google_login_enabled}, 200 if ready else 503
        return {'status': 'ok', 'google_login_enabled': cfg.google_login_enabled}

    @app.route('/projects', methods=['GET', 'POST'])
    @app.route('/projects/<project_id>', methods=['GET', 'POST'])
    def managed_project(project_id=None):
        if not cfg.google_login_enabled:
            return form_page(status=503)
        owner = account()
        if owner is None:
            return form_page(error='Sign in with Google to manage your project news.',
                             status=401 if request.method == 'POST' else 200)
        db = store()
        saved = None
        if project_id:
            saved = db.conn.execute('SELECT * FROM managed_projects WHERE id=? AND account_id=?',
                                    (project_id, owner['id'])).fetchone()
            if not saved:
                abort(404)
        values = dict(saved) if saved else {
            'author': owner['name'], 'language': 'en', 'source_kind': 'github', 'interval_hours': 6,
            'headline_template': project_automation.DEFAULT_HEADLINE,
            'summary_template': project_automation.DEFAULT_SUMMARY,
        }
        error, preview, status = None, None, 200
        if request.method == 'POST':
            check_csrf()
            values = request.form.to_dict()
            try:
                clean = project_automation.validate(values)
                if request.form.get('action') == 'preview':
                    preview = project_automation.preview(clean)
                else:
                    project_id = project_automation.save(db, owner['id'], clean, project_id)
                    return redirect(url_for('managed_project', project_id=project_id, saved='1'), code=303)
            except projects.SubmissionError as exc:
                error, status = str(exc), exc.status
        managed = db.conn.execute('SELECT * FROM managed_projects WHERE account_id=? ORDER BY title',
                                  (owner['id'],)).fetchall()
        return render_template('projects.html', cfg=cfg, owner=owner, projects=managed, values=values,
                               project_id=project_id, languages=LANGUAGES, csrf=csrf_token(),
                               error=error, preview=preview, saved=saved, draft_owner=owner_tag(owner['id']),
                               saved_notice=request.args.get('saved') == '1'), status

    @app.get('/')
    @app.get('/<path:filename>')
    def static_site(filename='index.html'):
        # Also supports local development without a separate Caddy instance.
        # Reader links share index.html?lang=… even without client-side navigation.
        directory, separator, name = filename.rpartition('/')
        if name == 'index.html':
            code = request.args.get('lang', '').upper()
            language = 'zh-TW' if code == 'ZH-TW' else PUBLIC_LANGUAGE_CODES.get(code)
            if language:
                filename = directory + separator + page_name(language)
        if filename in ('ppt', 'ppt/'):
            filename = 'ppt.html'
        if filename in ('style.css', 'theme.js', 'theme-transition.css', 'account.js', 'account.css', 'login.css', 'entry-motion.js', 'entry-motion.css'):
            return send_from_directory(app.root_path + '/templates', filename)
        if filename in branding.values() and not (cfg.site_dir / filename).is_file():
            return send_from_directory(app.root_path + '/../assets', 'logo.png')
        return send_from_directory(cfg.site_dir, filename)

    return app
