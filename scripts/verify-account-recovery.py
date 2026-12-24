#!/usr/bin/env python3
"""Check in a real browser that unpublished text survives, and published text never returns.

  python scripts/verify-account-recovery.py http://127.0.0.1:8861

Needs a running scripts/design-review/preview.py server; local previews only.
"""
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

TITLE, BODY = 'Shared tool library opens', 'Volunteers catalogued forty tools for neighbours to borrow.'


def main(base):
    assert urlsplit(base).hostname in ('127.0.0.1', 'localhost'), 'local previews only'
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 900), (820, 1180), (390, 844), (320, 640)):
            context = browser.new_context(viewport={'width': width, 'height': height}, locale='en-US')
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))

            def sign_in(path='/write%3Flang%3Den'):
                page.goto(f'{base}/__preview/sign-in?next={path}', wait_until='networkidle')

            def fill():
                page.fill('#title', TITLE)
                page.fill('#description', BODY)
                page.check('[name=owner_confirmed]')

            def publish():
                page.locator('#story-form button[value=publish]').click()
                page.wait_for_load_state('networkidle')

            def no_overflow():
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (width, page.url)

            # Session gone while sending: the note appears, signing in fills the text back.
            sign_in(); fill(); context.clear_cookies(); publish()
            expect(page.locator('[data-draft-kept]')).to_be_visible(); no_overflow()
            sign_in()
            expect(page.locator('#title')).to_have_value(TITLE)
            expect(page.locator('#description')).to_have_value(BODY)
            expect(page.locator('[data-draft-notice]')).to_be_visible()
            expect(page.locator('[name=owner_confirmed]')).not_to_be_checked(); no_overflow()
            # Changing language keeps both the text and the notice.
            page.locator('.language-trigger').click()
            page.locator('.language-menu [data-language=ko]').click()
            expect(page.locator('html')).to_have_attribute('lang', 'ko')
            expect(page.locator('#title')).to_have_value(TITLE)
            expect(page.locator('[data-draft-notice]')).to_be_visible()
            page.locator('[data-draft-discard]').click()
            expect(page.locator('#title')).to_have_value('')
            sign_in()
            expect(page.locator('#title')).to_have_value('')

            # Expired form token: the error page leads back to a filled form.
            fill()
            page.evaluate("document.querySelector('#story-form [name=csrf]').value = 'stale'")
            publish()
            expect(page.locator('[data-draft-kept]')).to_be_visible(); no_overflow()
            page.locator('.login-actions .button-primary').click()
            expect(page.locator('#title')).to_have_value(TITLE)

            # Signing out forgets it. Another form never receives it.
            page.goto(base + '/submit?lang=en', wait_until='networkidle')
            expect(page.locator('#title')).to_have_value('')
            page.goto(base + '/auth/sign-in?lang=en', wait_until='networkidle')
            page.locator('[data-logout-form] button').click()
            page.wait_for_load_state('networkidle')
            sign_in()
            expect(page.locator('#title')).to_have_value('')

            # A lost response has an unknown fate, so the text is not offered again.
            fill()
            page.route('**/write', lambda route: route.abort() if route.request.method == 'POST' else route.continue_())
            page.locator('#story-form button[value=publish]').click()
            page.wait_for_timeout(300)
            page.unroute('**/write')
            sign_in()
            expect(page.locator('#title')).to_have_value('')

            # Saved but not yet rebuilt, then published: never offered again.
            fill(); page.request.get(base + '/__preview/fail-next-build'); publish()
            expect(page.locator('.form-notice--warning')).to_be_visible()
            sign_in()
            expect(page.locator('#title')).to_have_value('')

            # Localised errors still mark the exact field.
            sign_in('/write%3Flang%3Dja'); fill(); page.fill('#evidence', 'not a link'); publish()
            expect(page.locator('#evidence')).to_have_attribute('aria-invalid', 'true')
            expect(page.locator('#evidence-error')).to_contain_text('根拠リンク'); no_overflow()

            for path in ('/no-such-page', '/posts/424242/index.zh-TW.html', '/', '/index.ja.html', '/index.ko.html'):
                page.goto(base + path, wait_until='networkidle'); no_overflow()
                small = page.evaluate("""[...document.querySelectorAll('.masthead-actions a, .masthead-actions summary')]
                    .map(e => e.getBoundingClientRect()).filter(r => r.width < 43.5 || r.height < 43.5).length""")
                assert not small, (width, path, 'masthead target under 44px')
            page.goto(base + '/no-such-page', wait_until='networkidle')
            page.locator('.language-trigger').click()
            page.locator('.language-menu [data-language=ja]').click()
            expect(page.locator('html')).to_have_attribute('lang', 'ja')
            assert not errors, errors
            context.close()
            print(f'{width}x{height}: ok', flush=True)
        browser.close()


if __name__ == '__main__':
    main(sys.argv[1].rstrip('/'))
