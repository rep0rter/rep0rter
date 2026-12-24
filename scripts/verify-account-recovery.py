#!/usr/bin/env python3
"""Check in a real browser that unpublished text survives, and published text never returns.

  python scripts/verify-account-recovery.py http://127.0.0.1:8861 [width ...]

Needs a running scripts/design-review/preview.py server; local previews only.
"""
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

TITLE, BODY = 'Shared tool library opens', 'Volunteers catalogued forty tools for neighbours to borrow.'


def main(base, widths):
    assert urlsplit(base).hostname in ('127.0.0.1', 'localhost'), 'local previews only'
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 900), (820, 1180), (390, 844), (320, 640)):
            if widths and str(width) not in widths:
                continue
            context = browser.new_context(viewport={'width': width, 'height': height}, locale='en-US')
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))

            def sign_in(path='/write%3Flang%3Den', account='writer'):
                page.goto(f'{base}/__preview/sign-in?account={account}-{width}&next={path}', wait_until='networkidle')

            def expire():
                page.evaluate("document.querySelector('#story-form [name=csrf]').value = 'stale'")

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
            expire(); publish()
            expect(page.locator('[data-draft-kept]')).to_be_visible(); no_overflow()
            page.locator('.login-actions .button-primary').click()
            expect(page.locator('#title')).to_have_value(TITLE)

            # Someone else signing in on this tab never sees it, and it is gone afterwards.
            sign_in(account='other')
            expect(page.locator('#title')).to_have_value('')
            sign_in()
            expect(page.locator('#title')).to_have_value('')
            fill(); expire(); publish()

            # Signing out forgets it. Another form never receives it.
            page.goto(base + '/submit?lang=en', wait_until='networkidle')
            expect(page.locator('#title')).to_have_value('')
            page.goto(base + '/auth/sign-in?lang=en', wait_until='networkidle')
            page.locator('[data-logout-form] button').click()
            page.wait_for_load_state('networkidle')
            sign_in()
            expect(page.locator('#title')).to_have_value('')

            def switch(language):
                page.locator('.language-trigger').click()
                page.locator(f'.language-menu [data-language={language}]').click()
                expect(page.locator('html')).to_have_attribute('lang', language)

            # Changing language after a new attempt must not reuse the earlier "not published".
            sign_in(account='switcher'); fill(); page.fill('#evidence', 'not a link'); publish()
            page.fill('#evidence', '')
            # A 204 leaves the page in place, as pressing Stop does.
            page.route('**/write', lambda route: route.fulfill(status=204) if route.request.method == 'POST' else route.continue_())
            page.locator('#story-form button[value=publish]').click()
            page.wait_for_timeout(300)
            page.unroute('**/write')
            switch('ja')
            sign_in(account='switcher')
            expect(page.locator('#title')).to_have_value('')

            # Another person signs in from another tab, then this tab changes language.
            fill(); context.clear_cookies(); publish()
            expect(page.locator('[data-draft-kept]')).to_be_visible()
            page.request.get(f'{base}/__preview/sign-in?account=visitor-{width}&next=/write')
            switch('ja')
            expect(page.locator('#title')).to_have_value('')

            # A lost response has an unknown fate, so the text is not offered again.
            fill()
            page.route('**/write', lambda route: route.abort() if route.request.method == 'POST' else route.continue_())
            page.locator('#story-form button[value=publish]').click()
            page.wait_for_timeout(300)
            page.unroute('**/write')
            sign_in()
            expect(page.locator('#title')).to_have_value('')

            # Saved but not yet rebuilt: no later answer to that form offers the text again.
            def after_saving(name, follow_up):
                sign_in(account=name); fill()
                page.request.get(base + '/__preview/fail-next-build'); publish()
                expect(page.locator('.form-notice--warning')).to_be_visible()
                follow_up()
                expect(page.locator('[data-draft-kept]:visible')).to_have_count(0)
                sign_in(account=name)
                expect(page.locator('#title')).to_have_value('')

            def preview():
                page.locator('#story-form button[value=preview]').click()
                page.wait_for_load_state('networkidle')

            after_saving('saved', lambda: None)
            after_saving('previewed', preview)
            after_saving('invalid', lambda: (page.fill('#evidence', 'not a link'), publish()))
            after_saving('expired', lambda: (expire(), publish()))
            after_saving('signed-out', lambda: (context.clear_cookies(), publish()))

            # Localised errors still mark the exact field.
            sign_in('/write%3Flang%3Dja'); fill(); page.fill('#evidence', 'not a link'); publish()
            expect(page.locator('#evidence')).to_have_attribute('aria-invalid', 'true')
            expect(page.locator('#evidence-error')).to_contain_text('参考リンク'); no_overflow()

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
    main(sys.argv[1].rstrip('/'), sys.argv[2:])
