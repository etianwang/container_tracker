"""
抓取器基类
所有抓取器继承此类，实现 fetch() 方法

返回数据格式（标准化）:
{
    "container":  "MRSU6845613",
    "carrier":    "Maersk Line",
    "from_port":  "HAIPHONG - LACH HUYEN",
    "to_port":    "CHICAGO",
    "status":     "Empty container return • CHICAGO, UNITED STATES • 30 Apr 2026",
    "updated":    "Last updated: 26 days ago",
    "events": [
        {
            "loc":       "Haiphong\nMatran Depot",
            "milestone": "Gate out Empty\n14 Mar 2026 20:18"
        },
        ...
    ]
}
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
import json
import time


class CarrierQueryError(RuntimeError):
    """A known upstream failure that can be shown to the user."""


class BaseGrabber(ABC):
    """所有抓取器的基类"""

    NAME = 'base'          # 抓取器标识符，子类必须覆盖
    CARRIERS = []          # 支持的承运商名称列表

    def __init__(self, container_no: str):
        self.container_no = container_no.upper().strip()
        self.on_status = None  # 进度回调，由 FetchWorker 注入
        
    @abstractmethod
    async def fetch(self) -> dict:
        """
        抓取并返回标准格式的追踪数据。
        抛出异常表示失败，调用方捕获处理。
        """
        raise NotImplementedError

    def _empty_result(self) -> dict:
        """返回空结果骨架"""
        return {
            'container': self.container_no,
            'carrier':   '',
            'from_port': '',
            'to_port':   '',
            'status':    '',
            'updated':   '',
            'events':    []
        }

    @staticmethod
    async def _wait_for(tab, selector: str, timeout: float = 20, *,
                        no_result: str = '', no_result_message: str = '',
                        extract: str | None = None, prepare: str | Callable[[], str] = 'false'):
        deadline = time.monotonic() + timeout
        ready = f'({extract}) || ""' if extract else '"ready"'
        probe = f'''(() => {{
            const heading = document.querySelector('h1')?.textContent?.trim().toLowerCase();
            if (document.title.trim().toLowerCase() === 'access denied' || heading === 'access denied') {{
                return 'blocked';
            }}
            if (__TRACKER_PREPARE__) return '';
            const noResult = {json.dumps(no_result)};
            if (noResult && document.body?.innerText.includes(noResult)) return 'empty';
            return document.querySelector({json.dumps(selector)}) ? {ready} : '';
        }})()'''
        while time.monotonic() < deadline:
            preparation = prepare() if callable(prepare) else prepare
            state = await tab.evaluate(probe.replace('__TRACKER_PREPARE__', preparation))
            if state == 'blocked':
                raise CarrierQueryError('官网拒绝访问。')
            if state == 'empty':
                raise CarrierQueryError(no_result_message)
            if state:
                return json.loads(state) if extract else None
            await tab.sleep(0.5)
        raise TimeoutError(f'等待页面元素超时：{selector}')

    @staticmethod
    def _parse_nodriver(raw: list) -> dict:
        """
        解析 nodriver evaluate() 返回的嵌套格式
        raw 是 list of [key, {type, value}] 对
        """
        result = {}
        for item in raw:
            key = item[0]
            val = item[1]
            if key == 'events':
                events = []
                for ev in val.get('value', []):
                    obj = {}
                    for kv in ev.get('value', []):
                        obj[kv[0]] = (
                            kv[1].get('value', '')
                            if isinstance(kv[1], dict) else kv[1]
                        )
                    events.append(obj)
                result['events'] = events
            else:
                result[key] = (
                    val.get('value', '')
                    if isinstance(val, dict) else val
                )
        return result
