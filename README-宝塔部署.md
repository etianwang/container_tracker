# 集装箱追踪部署

Web 服务使用 FastAPI、SQLite 和独立 Python 抓取进程。生产部署运行一个 Uvicorn 进程，内部同时处理最多两个查询任务，每个任务可并行检查多个承运商。

## 本地启动

安装 Python 3.12 和 Chrome 或 Chromium，然后在项目目录运行。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn web_app:app --host 127.0.0.1 --port 8080
```

打开 [本地查询页](http://127.0.0.1:8080)。Windows 可执行 `py -3.12 -m pip install -r requirements.txt` 后运行 `run-web.bat`。

## 从 PHP 迁移

停止旧站点的 PHP 查询入口及后台任务后，备份 `data/`，再将其放到新项目目录下。首次启动会更新 SQLite 表结构，原有查询历史和备注继续可用。查询会逐步生成新格式缓存。可通过 `TRACKER_DB` 指定数据库绝对路径。

## 宝塔与 systemd

1. 将项目放到服务器目录，例如 `/opt/container-tracker`，并按本地启动步骤安装虚拟环境和依赖。
2. 使用专用普通系统用户运行服务，并授权该用户读取项目以及读写 `data/`。服务启动时会创建数据库，抓取失败日志写入 `data/logs/tracker.log`。
3. 将以下配置保存到 `/etc/systemd/system/container-tracker.service`，按实际情况替换用户和路径。

```ini
[Unit]
Description=Container Tracker
After=network.target

[Service]
User=tracker
WorkingDirectory=/opt/container-tracker
ExecStart=/opt/container-tracker/.venv/bin/python -m uvicorn web_app:app --host 127.0.0.1 --port 8080
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now container-tracker
sudo journalctl -u container-tracker -f
```

在宝塔将站点根路径反向代理到 `http://127.0.0.1:8080`，保留原始 Host 和转发协议信息。查询历史由该实例共用，团队访问可由 Nginx 或现有访问网关统一控制。

## 服务器显示环境（Xvfb）

Maersk、MSC 等官网会拒绝无头 Chrome，表现为 `HTTP 403`、`Access Denied` 或 `官网拒绝访问`。因此 Linux 服务器上的抓取需要真实显示。

项目会在没有 `DISPLAY` 时自动为每个查询任务启动私有 Xvfb，查询结束随进程回收，不需要手动执行 `xvfb-run`，也不需要维护 `XAUTHORITY`。只需安装 Xvfb：

```bash
sudo apt-get update && sudo apt-get install -y xvfb
```

- 如果服务环境里残留 `TRACKER_HEADLESS=1`，请删除；它会强制无头模式，官网仍会拒绝。
- 未安装 Xvfb 时程序回退无头模式，并在输出中提示 `未找到可用的显示服务`，此时前端大概率只看到 403。

不依赖宝塔环境变量，可直接验证（不再需要 `DISPLAY`、`XAUTHORITY`）：

```bash
cd /www/wwwroot/tracking
sudo -u www -H .venv/bin/python tracker_cli.py MIEU3117530 maersk
```

看到 `TRACKER_JSON={"ok": true, ...}` 后，在宝塔重启 Python 项目（或 `sudo systemctl restart container-tracker`），再从前端重新查询。失败详情见 `data/logs/tracker.log`。

## 并发与重试

服务默认同时运行两个查询任务（`web_app.py` 的 `WORKERS`）。Maersk 会拒绝同一来源的并发会话，因此每个任务在查 Maersk 前会获取跨进程文件锁，保证同一时刻只有一个 Maersk 浏览器；遇到 `HTTP 403`/`429` 时会关闭该浏览器、等待 3 秒后用新浏览器重试一次（与手动重跑 CLI 的效果相同）。

`tracker_worker.py` 和 `grabbers/` 是在每次任务时从磁盘加载的，更新这些文件后不需要重启 uvicorn；只有 `web_app.py` 的改动需要重启。

## 17TRACK

按需在服务环境中设置 `TRACK17_TOKEN`，或者把密钥保存在项目的 `data/17track.key`，仅授权服务用户读取。自动查询在官方实时抓取未返回结果后使用 17TRACK。注册查询可能消耗账户额度。设置服务环境变量 `TRACK17_ENABLED=0` 可临时仅查询官网。

17TRACK 后台需要把服务器的出口 IP 加入白名单，否则接口返回 `401 (IP address is not in whitelist)`，自动兜底会一直失败。出口 IP 用 `curl -s https://api.ipify.org` 查看（注意服务器可能走 IPv6）。失败详情会写进 `data/logs/tracker.log` 的 `carrier=17track` 行。

Maersk 的 Akamai 拦截是概率性的，即使有头运行也会偶发 `HTTP 403`；worker 会自动重试一次，仍失败时依赖 17TRACK 兜底，所以白名单务必配好。

Maersk、MSC、COSCO 支持站内实时查询。OOCL、Hapag-Lloyd、ONE 和 ZIM 打开承运商官网。部署后用一个有效箱号验证冷查询和缓存命中，再从历史记录重新查询。

## 本地测试

浏览器测试使用临时 SQLite 和模拟承运商结果。安装测试依赖后执行以下命令。

```bash
.venv/bin/python -m pip install playwright
.venv/bin/python -m playwright install chromium
.venv/bin/python test_web.py
```

不依赖浏览器的单元测试：

```bash
.venv/bin/python test_display.py
.venv/bin/python test_worker.py
.venv/bin/python tracker_cli.py --self-test
```
