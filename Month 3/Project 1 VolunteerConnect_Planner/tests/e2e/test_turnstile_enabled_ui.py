"""Stage A3 Playwright E2E UI verification when Cloudflare Turnstile is enabled."""
from playwright.sync_api import Browser, BrowserContext, Page, Route, expect

from tests.e2e.conftest import BrowserTelemetry

MOCK_CF_API_JS = """
window.__vcTurnstileResetCount = 0;
window.turnstile = {
  render: function () {},
  reset: function () {
    window.__vcTurnstileResetCount += 1;
  }
};
(function renderMockWidgets() {
  document.querySelectorAll('.cf-turnstile').forEach(function (el) {
    if (!el.firstElementChild) {
      var box = document.createElement('div');
      box.setAttribute('data-mock-turnstile-frame', '1');
      box.style.width = '300px';
      box.style.height = '65px';
      box.style.display = 'block';
      el.appendChild(box);
    }
  });
})();
"""


def _new_tracked_context(browser: Browser, base_url: str) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport={'width': 1366, 'height': 900})
    page = context.new_page()

    def _mock_cf_script(route: Route) -> None:
        route.fulfill(
            status=200,
            content_type='application/javascript',
            body=MOCK_CF_API_JS,
        )

    page.route('https://challenges.cloudflare.com/turnstile/v0/api.js*', _mock_cf_script)

    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


def test_turnstile_enabled_widgets_callbacks_retry_and_mobile_layout(
    browser: Browser,
    base_url: str,
):
    """Verify Turnstile widget attributes, callback banners, retry reset, secret exclusion, and mobile width."""
    ctx, page, telemetry = _new_tracked_context(browser, base_url)

    try:
        expected = {
            '/login/': 'login',
            '/register/': 'register',
            '/password-reset/': 'password_reset',
            '/verify-email/resend/': 'resend_verification',
        }
        for path, action in expected.items():
            page.goto(f'{base_url}{path}', wait_until='load')
            widget = page.locator('.cf-turnstile')
            expect(widget).to_have_count(1)
            expect(widget).to_have_attribute('data-action', action)
            expect(widget).to_have_attribute('data-theme', 'light')
            expect(page.locator('script[src*="challenges.cloudflare.com/turnstile/v0/api.js"]')).to_have_count(1)

            # Secret key must never appear anywhere in rendered HTML
            html = page.content()
            assert '1x0000000000000000000000000000000AA' not in html

            # Verify horizontal centering of the 300px Turnstile widget inside the form stack
            geom = page.evaluate("""() => {
              const form = document.querySelector('form.form-stack');
              const widget = document.querySelector('.cf-turnstile');
              const fRect = form.getBoundingClientRect();
              const wRect = widget.getBoundingClientRect();
              const leftGap = wRect.left - fRect.left;
              const rightGap = fRect.right - wRect.right;
              return { leftGap, rightGap, diff: Math.abs(leftGap - rightGap), width: wRect.width };
            }""")
            assert geom['width'] == 300
            assert geom['diff'] <= 2.0, f'Expected centered Turnstile widget on {path}, got {geom}'

        # Exercise expired -> error -> retry -> success callbacks on /login/
        page.goto(f'{base_url}/login/', wait_until='load')
        feedback = page.locator('[data-turnstile-feedback]')
        status = page.locator('[data-turnstile-status]')
        retry_btn = page.locator('[data-turnstile-retry]')

        expect(feedback).to_be_hidden()

        page.evaluate('window.vcTurnstileOnExpired()')
        expect(feedback).to_be_visible()
        expect(status).to_contain_text('expired')
        expect(retry_btn).to_be_visible()

        page.evaluate('window.vcTurnstileOnError()')
        expect(status).to_contain_text('could not load or verify')
        expect(retry_btn).to_be_visible()

        retry_btn.click()
        expect(feedback).to_be_hidden()
        assert page.evaluate('window.__vcTurnstileResetCount') == 1

        page.evaluate('window.vcTurnstileOnExpired()')
        expect(feedback).to_be_visible()
        page.evaluate('window.vcTurnstileOnSuccess()')
        expect(feedback).to_be_hidden()

        # Mobile responsiveness (no horizontal overflow on auth card)
        page.set_viewport_size({'width': 390, 'height': 844})
        overflow = page.evaluate('document.documentElement.scrollWidth > window.innerWidth')
        assert overflow is False

        telemetry.assert_clean()
    finally:
        ctx.close()
