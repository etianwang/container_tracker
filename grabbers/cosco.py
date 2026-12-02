"""COSCO Shipping 公共货物追踪页面抓取器。"""

import os

from .base import BaseGrabber

TRACKING_URL = 'https://elines.coscoshipping.com/scct/public/ct/base?lang=en&number={no}&trackingType=CONTAINER'

_ACCEPT_COOKIES = """(() => {
    const button = Array.from(document.querySelectorAll('button')).find(element =>
        /^(Accept all|Allow all|允许全部|接受全部)$/i.test(element.innerText.trim())
        && element.getClientRects().length > 0
        && getComputedStyle(element).visibility === 'visible');
    if (!button) return false;
    button.click();
    return true;
})()"""

_JS = r'''(() => {
    const events = Array.from(document.querySelectorAll('tbody.ant-table-tbody tr'))
        .map(row => Array.from(row.querySelectorAll('td'), cell => cell.innerText.trim()))
        .filter(cells => cells.length >= 3 && cells[0] && cells[1])
        .map(([name, date, loc]) => ({loc, milestone: [name, date].join('\n')}));
    return events.length ? JSON.stringify(events) : '';
})()'''


class CoscoGrabber(BaseGrabber):
    NAME = 'cosco'
    CARRIERS = ['COSCO Shipping', 'COSCO', 'China Shipping']

    async def fetch(self) -> dict:
        import nodriver as uc

        browser = await uc.start(headless=os.environ.get('TRACKER_HEADLESS') == '1', browser_args=['--window-size=1280,900'])
        try:
            tab = await browser.get(TRACKING_URL.format(no=self.container_no))
            events = await self._wait_for(
                tab, 'tbody.ant-table-tbody tr', no_result='No results found',
                no_result_message='官网查无结果，仅提供在运或近六个月内完成的运单。',
                extract=_JS, prepare=_ACCEPT_COOKIES,
            )
            return {
                'container': self.container_no, 'carrier': 'COSCO Shipping',
                'from_port': '', 'to_port': '', 'updated': '',
                'status': events[0]['milestone'].split('\n', 1)[0], 'events': events,
            }
        finally:
            browser.stop()
