"""MSC Mediterranean Shipping 官网查询抓取器。"""

import asyncio
import json
import os
from .base import BaseGrabber

TRACKING_URL = 'https://www.msc.com/en/track-a-shipment'

_ACCEPT_COOKIES = """(() => {
    const button = document.querySelector('#onetrust-accept-btn-handler');
    if (!button?.getClientRects().length || getComputedStyle(button).visibility !== 'visible') return false;
    button.click();
    return true;
})()"""

_JS = r'''(() => {
    const clean = value => (value || '').trim();
    const lines = value => clean(value).split('\n').map(clean).filter(Boolean);
    const detail = lines(document.querySelector('.msc-flow-tracking__details')?.innerText);
    const field = name => detail.includes(name) ? detail[detail.indexOf(name) + 1] || '' : '';
    const container = field('Container Number').replace(/\s+/g, '').toUpperCase();
    if (container !== EXPECTED_CONTAINER) return '';
    const cells = Array.from(document.querySelectorAll('.msc-flow-tracking__tracking .msc-flow-tracking__cell')).map(row => clean(row.innerText)).filter(Boolean);
    const events = [];
    for (let i = 0; i + 2 < cells.length; i++) if (/^\d{2}\/\d{2}\/\d{4}$/.test(cells[i])) events.push({loc: cells[i + 1], milestone: cells[i + 2] + '\n' + cells[i]});
    const summary = lines(document.querySelector('.msc-flow-tracking__container')?.innerText);
    const latest = summary.includes('Latest move') ? summary[summary.indexOf('Latest move') + 1] || '' : '';
    if (!latest && !events.length) return '';
    return JSON.stringify({container, carrier: 'MSC', from_port: field('Shipped From'), to_port: field('Shipped To'), status: latest ? 'Latest move · ' + latest : '', updated: '', events});
})()'''


class MscGrabber(BaseGrabber):
    NAME = 'msc'
    CARRIERS = ['MSC']

    async def fetch(self) -> dict:
        import nodriver as uc
        browser = await uc.start(headless=os.environ.get('TRACKER_HEADLESS') == '1', browser_args=['--window-size=1280,900'])
        try:
            tab = await browser.get(TRACKING_URL)
            await self._wait_for(tab, 'form.js-form #trackingNumber', prepare=_ACCEPT_COOKIES)
            # MSC 的查询表单由 Alpine 驱动，原生 input 事件会同步其状态。
            await tab.evaluate(f'''(() => {{
                const input = document.querySelector('form.js-form #trackingNumber');
                if (!input) throw new Error('MSC tracking form not found');
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, {json.dumps(self.container_no)});
                input.dispatchEvent(new Event('input', {{bubbles: true}}));
                input.form.requestSubmit();
            }})()''')
            return await self._wait_for(
                tab, '.msc-flow-tracking__details',
                prepare=_ACCEPT_COOKIES,
                no_result='No results found for this Container number',
                no_result_message='MSC 官网查无此箱号的运踪。',
                extract=_JS.replace('EXPECTED_CONTAINER', json.dumps(self.container_no)),
            )
        finally:
            browser.stop()


if __name__ == '__main__':
    import sys, json
    no = sys.argv[1] if len(sys.argv) > 1 else 'MSCU1234567'

    async def _test():
        grabber = MscGrabber(no)
        result  = await grabber.fetch()
        print(json.dumps(result, ensure_ascii=False, indent=2))

    asyncio.run(_test())
