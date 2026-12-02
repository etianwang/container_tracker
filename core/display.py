"""为无桌面 Linux 服务器提供真实显示，让 Chrome 以有头模式运行。

Maersk、MSC 等官网会拒绝无头 Chrome（HTTP 403 或直接跳 Access Denied）。
服务器上没有 DISPLAY 时，这里会为一次查询启动一个私有 Xvfb，查询进程
结束后自动回收；行为与 `xvfb-run` 相同，但不需要手动维护显示号和
XAUTHORITY。
"""

import os
import select
import shutil
import subprocess
import sys
import time

STARTUP_TIMEOUT = 10
WARNING = ('未找到可用的显示服务（Xvfb 未安装或启动失败），已回退到无头浏览器；'
           'Maersk/MSC 可能返回 HTTP 403。请安装 xvfb 后重启服务。')


class VirtualDisplay:
    """一个由当前进程启动、随当前进程回收的 Xvfb 实例。"""

    def __init__(self, process: subprocess.Popen, display: str):
        self.process = process
        self.display = display

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if os.environ.get('DISPLAY') == self.display:
            os.environ.pop('DISPLAY', None)


def _start_xvfb() -> VirtualDisplay | None:
    """启动 Xvfb，并读取它选中的显示号（通过 -displayfd）。"""
    read_fd, write_fd = os.pipe()
    try:
        process = subprocess.Popen(
            ['Xvfb', '-displayfd', str(write_fd), '-screen', '0', '1280x900x24',
             '-nolisten', 'tcp', '-ac'],
            pass_fds=(write_fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        os.close(read_fd)
        return None
    finally:
        os.close(write_fd)

    output = b''
    try:
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while b'\n' not in output and time.monotonic() < deadline and process.poll() is None:
            if select.select([read_fd], [], [], 0.2)[0]:
                chunk = os.read(read_fd, 64)
                if not chunk:
                    break
                output += chunk
    finally:
        os.close(read_fd)

    if b'\n' not in output:
        process.kill()
        process.wait()
        return None
    number = output.split(b'\n', 1)[0].decode('ascii', 'ignore').strip()
    return VirtualDisplay(process, f':{number}')


def _usable_display(value: str) -> bool:
    """判断环境里的 DISPLAY 是否还能连上（残留的 :99 会让 Chrome 直接失败）。"""
    if not value.startswith(':'):
        return True
    number = value[1:].split('.', 1)[0]
    return os.path.exists(f'/tmp/.X11-unix/X{number}')


def prepare() -> VirtualDisplay | None:
    """确保浏览器能以有头模式启动。

    返回需要由调用方在结束时 stop() 的 VirtualDisplay；如果已有可用显示、
    或显式使用无头模式，则返回 None。同时把 TRACKER_HEADLESS 设置成最终
    应采用的值，供抓取器读取。
    """
    try:
        return _prepare()
    except Exception as exc:  # 显示只是增强，任何异常都不应让整次查询失败
        print(f'初始化显示失败：{exc}', file=sys.stderr)
        return None


def _prepare() -> VirtualDisplay | None:
    if sys.platform != 'linux':
        return None
    if os.environ.get('TRACKER_HEADLESS', '').strip() == '1':
        if shutil.which('Xvfb'):
            print('TRACKER_HEADLESS=1：使用无头浏览器，Maersk/MSC 可能返回 HTTP 403。', file=sys.stderr)
        return None

    current = os.environ.get('DISPLAY', '').strip()
    if current and not _usable_display(current):
        os.environ.pop('DISPLAY', None)

    display = None
    if not os.environ.get('DISPLAY') and shutil.which('Xvfb'):
        display = _start_xvfb()
        if display:
            os.environ['DISPLAY'] = display.display
            print(f'已启动 Xvfb 虚拟显示 {display.display}。', file=sys.stderr)

    if os.environ.get('DISPLAY'):
        os.environ['TRACKER_HEADLESS'] = '0'
        return display

    # 没有显示又装不了 Xvfb 时不要强行走有头模式，否则 Chrome 直接起不来。
    os.environ['TRACKER_HEADLESS'] = '1'
    print(WARNING, file=sys.stderr)
    return None
