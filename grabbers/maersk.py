"""
Maersk Line 抓取器
适用前缀: MSKU MRKU SUDU SEAU TEMU TGHU TGBU TCKU TIIU TRHU CAAU DFSU BANQ FFAU SEKU

使用 nodriver 打开 Maersk 官网追踪页，等待渲染后提取数据。
依赖: pip install nodriver
"""

import asyncio
import json
import os
import time
from urllib.parse import urlsplit

from .base import BaseGrabber, CarrierQueryError

TRACKING_URL = 'https://www.maersk.com/tracking/{no}'

_PREPARE_PAGE = r'''(() => {
    const visible = element => element.getClientRects().length > 0
        && getComputedStyle(element).visibility === 'visible';
    const button = Array.from(document.querySelectorAll(
        '[data-test="coi-allow-all-button"], [data-test="coi-allow-all-button-mobile"]'
    )).find(visible);
    if (button) {
        button.click();
        return true;
    }

    const close = document.querySelector('button[data-test="skipButton"]');
    if (close && visible(close)) {
        close.click();
        return true;
    }

    const app = document.querySelector('#maersk-app');
    const input = app?.querySelector('#mc-input-track-input')
        || app?.querySelector('#track-input')?.shadowRoot?.querySelector('#mc-input-track-input');
    const searchPath = '/tracking/';
    const fallbackKey = 'honsen-maersk-form-' + EXPECTED_CONTAINER;
    if (input && visible(input) && !document.querySelector('[data-test="ocean-design-bl-value"]')
        && !document.body.innerText.includes('No results found')) {
        if (location.pathname.replace(/\/$/, '') !== searchPath.replace(/\/$/, '')) {
            if (!sessionStorage.getItem(fallbackKey)) {
                app.dataset.trackerWaitingSince ??= String(performance.now());
                if (!WAIT_FOR_REQUEST && performance.now() - Number(app.dataset.trackerWaitingSince) >= 3000) {
                    sessionStorage.setItem(fallbackKey, '1');
                    location.assign(searchPath);
                    return true;
                }
            }
        } else if (!app.dataset.trackerSubmitted) {
            if (input.value !== EXPECTED_CONTAINER) {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, EXPECTED_CONTAINER);
                input.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
                input.dispatchEvent(new Event('change', {bubbles: true}));
                return true;
            }
            const control = app.querySelector('[data-test="track-button"]');
            const submit = control?.shadowRoot?.querySelector('button') || control;
            if (submit && visible(submit) && !submit.disabled && !submit.hasAttribute('disabled')
                && submit.getAttribute('aria-disabled') !== 'true') {
                app.dataset.trackerSubmitted = 'true';
                submit.click();
                return true;
            }
        }
    }

    const toggle = document.querySelector('[data-test="completed-events-toggle"]');
    if (toggle && visible(toggle) && /^View \d+ events? completed/i.test(toggle.textContent.trim())
        && !toggle.dataset.trackerClicked) {
        toggle.dataset.trackerClicked = 'true';
        const button = toggle.closest('mc-accordion-item')?.shadowRoot?.querySelector('button');
        (button || toggle).click();
        return true;
    }
    return false;
})()'''

_JS = r'''(() => {
    const q  = s => document.querySelector(s);
    const qa = s => Array.from(document.querySelectorAll(s));
    const text = (root, selector) => root?.querySelector(selector)?.innerText.trim() || '';

    const actualContainer = text(document, '[data-test="ocean-design-bl-value"]');
    if (actualContainer.replace(/\s+/g, '').toUpperCase() !== EXPECTED_CONTAINER) return '';
    const rows = qa('[data-test="container-event-row"]');
    const current = q('[data-test="container-event-current"]');
    const status = text(current, '[data-test="event-name"]');
    const events = rows.map(row => {
        const name = text(row, '[data-test="event-name"]');
        const date = text(row, '[data-test="event-date"]');
        const loc = text(row, '[data-test="event-location-city"]');
        return {loc, milestone: name && [name, date].filter(Boolean).join('\n')};
    }).filter(event => event.milestone);
    if (status) {
        const date = text(current, '[data-test="event-date"]');
        const loc = text(current, '[data-test="event-location-city"]');
        const milestone = [status, date].filter(Boolean).join('\n');
        if (!events.some(event => event.milestone === milestone && event.loc === loc)) {
            events.push({loc, milestone});
        }
    }
    if (!events.length) return '';

    return JSON.stringify({
        container: EXPECTED_CONTAINER,
        from_port: text(document, '[data-test="accordion-departure-city"]'),
        to_port:   text(document, '[data-test="accordion-arrival-city"]'),
        updated:   text(document, '[data-test="container-last-updated"]'),
        status,
        events
    });
})()'''


class MaerskGrabber(BaseGrabber):
    NAME     = 'maersk'
    CARRIERS = ['Maersk Line', 'Hamburg Sud', 'Sealand', 'Textainer', 'Triton International']

    async def fetch(self) -> dict:
        import nodriver as uc

        if self.on_status:
            self.on_status('⟳ 正在启动浏览器...')
        browser = await uc.start(
            headless=os.environ.get('TRACKER_HEADLESS') == '1',
            browser_args=['--window-size=1280,900'],
        )
        try:
            if self.on_status:
                self.on_status('⟳ 正在打开 Maersk 官网并处理弹窗...')
            tab = browser.tabs[0]
            tracking_path = f'/synergy/tracking/{self.container_no}'
            requests = {}
            status = None
            network_error = None

            def on_request(event):
                nonlocal status, network_error
                url = urlsplit(event.request.url)
                if event.request.method == 'GET' and url.hostname == 'api.maersk.com' and url.path == tracking_path:
                    requests[event.request_id] = time.monotonic()
                    status = network_error = None

            def on_response(event):
                nonlocal status
                if event.request_id in requests:
                    requests.pop(event.request_id)
                    status = int(event.response.status)

            def on_failure(event):
                nonlocal network_error
                if event.request_id in requests:
                    requests.pop(event.request_id)
                    network_error = event.error_text

            tab.add_handler(uc.cdp.network.RequestWillBeSent, on_request)
            tab.add_handler(uc.cdp.network.ResponseReceived, on_response)
            tab.add_handler(uc.cdp.network.LoadingFailed, on_failure)
            await tab.send(uc.cdp.network.enable())
            tab = await browser.get(TRACKING_URL.format(no=self.container_no))
            expected = json.dumps(self.container_no)
            prepare = _PREPARE_PAGE.replace('EXPECTED_CONTAINER', expected)

            def prepare_page():
                if status in (401, 403):
                    raise CarrierQueryError(f'Maersk 官网拒绝了查询请求（HTTP {status}）。')
                if status == 429:
                    raise CarrierQueryError('Maersk 官网限制了查询频率（HTTP 429）。')
                pending = any(time.monotonic() - started < 15 for started in requests.values())
                return prepare.replace('WAIT_FOR_REQUEST', json.dumps(pending or status == 200))

            try:
                data = await self._wait_for(
                    tab, '[data-test="ocean-design-bl-value"]', timeout=40,
                    prepare=prepare_page,
                    no_result='No results found',
                    no_result_message='Maersk 官网查无结果。',
                    extract=_JS.replace('EXPECTED_CONTAINER', expected),
                )
            except TimeoutError as exc:
                try:
                    state = await asyncio.wait_for(tab.evaluate("""JSON.stringify({
                        path: location.pathname,
                        form: !!document.querySelector('[data-test="track-input"]'),
                        submitted: !!document.querySelector('#maersk-app')?.dataset.trackerSubmitted,
                        result: !!document.querySelector('[data-test="ocean-design-bl-value"]')
                    })"""), timeout=0.8)
                except Exception:
                    raise exc from None
                network = json.dumps({
                    'http_status': status, 'pending': bool(requests), 'error': network_error,
                })
                raise TimeoutError(f'{exc}；Maersk 页面状态：{state}；查询请求：{network}') from exc
            data['carrier'] = 'Maersk Line'
            return data
        finally:
            browser.stop()


# ── 独立运行测试 ──────────────────────────────────
if __name__ == '__main__':
    import sys, json, warnings
    warnings.filterwarnings('ignore')  # 屏蔽 Windows asyncio 关闭警告

    no = sys.argv[1] if len(sys.argv) > 1 else 'MRSU6845613'

    async def _test():
        grabber = MaerskGrabber(no)
        result  = await grabber.fetch()
        print(json.dumps(result, ensure_ascii=False, indent=2))

    asyncio.run(_test())
