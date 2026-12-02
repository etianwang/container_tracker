"""
Maersk Line 抓取器
适用前缀: MSKU MRKU SUDU SEAU TEMU TGHU TGBU TCKU TIIU TRHU CAAU DFSU BANQ FFAU SEKU

使用 nodriver 打开 Maersk 官网追踪页，等待渲染后提取数据。
依赖: pip install nodriver
"""

import asyncio
import json
import os
from .base import BaseGrabber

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

        url = TRACKING_URL.format(no=self.container_no)
        if self.on_status:
            self.on_status('⟳ 正在启动浏览器...')
        browser = await uc.start(
            headless=os.environ.get('TRACKER_HEADLESS') == '1',
            browser_args=['--window-size=1280,900'],
        )
        try:
            if self.on_status:
                self.on_status('⟳ 正在打开 Maersk 官网并处理弹窗...')
            tab = await browser.get(url)
            data = await self._wait_for(
                tab, '[data-test="ocean-design-bl-value"]',
                prepare=_PREPARE_PAGE,
                no_result='No results found',
                no_result_message='Maersk 官网查无结果。',
                extract=_JS.replace('EXPECTED_CONTAINER', json.dumps(self.container_no)),
            )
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
