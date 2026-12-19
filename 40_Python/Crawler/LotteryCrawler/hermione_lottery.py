# -*- coding: utf-8 -*-
"""Hermione 彩票查询适配器（保留原始爬虫脚本，不改它们的 [新增] 记录方式）。

- 复用 jiangsu/get_data.py 与 national/get_data.py 的解析逻辑，以及 calc_prize /
  lottery_config 的选号与中奖计算；不修改 main.py / get_data.py / main.bat。
- [新增] 状态**只**来自两个子目录里共用的 history.ini：手动直接运行旧脚本、
  手动运行 All_in_one.bat、Hermione 定时查询、Hermione 手动查询都用同一份文件。
  本适配器不另存“已见/未读”标记。
- 不打开浏览器、不弹出 bat 窗口、不 pause；Hermione 通过子进程调用：
      python hermione_lottery.py --json --no-pause
  手动调用（无 --json）会直接打印可读结果，适合命令行窗口查看。
- 页面不可访问/解析失败时，按约定返回“体彩网页面不可用”（不伪造结果）。
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import warnings
from datetime import datetime
from pathlib import Path

try:
    import requests
except ImportError:  # pragma: no cover - 运行环境缺 requests 时给出可读信息
    requests = None

# 原 get_data.py 里有旧式正则裸字符串；Python 3.12+ 会发 SyntaxWarning，这里静音。
warnings.filterwarnings("ignore", category=SyntaxWarning)


BASE_DIR = Path(__file__).resolve().parent
LOTTERIES = (
    ("jiangsu", "江苏7位数"),
    ("national", "全国7星彩"),
)
PAGE_UNAVAILABLE = "体彩网页面不可用"
HISTORY_NAME = "history.ini"
HISTORY_ENCODING = "gbk"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/65.0.3325.146 Safari/537.36"
)
REQUEST_TIMEOUT = (8, 20)  # connect, read（秒）；体彩网偶尔慢响应，留足余量
FETCH_ATTEMPTS = 3
FETCH_BUDGET_SECONDS = 40.0
LOCK_WAIT_SECONDS = 75.0


class PageUnavailable(RuntimeError):
    """体彩网页面无法访问或页面结构异常。"""


class AdapterError(RuntimeError):
    """适配器自身运行错误（缺依赖、锁超时等）。"""


# ── 跨进程互斥：同一份 history.ini 同时只允许一个适配器查询 ────────────────
def _lock_path():
    import hashlib

    key = hashlib.sha1(str(BASE_DIR).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / ("hermione_lottery_%s.lock" % key)


class HistoryLock:
    """用 OS 文件锁把“读 history → 抓取 → 写 history”串行化，避免两次查询都报 [新增]。"""

    def __init__(self, wait_seconds=LOCK_WAIT_SECONDS):
        self.wait_seconds = wait_seconds
        self.path = _lock_path()
        self.handle = None

    def acquire(self):
        handle = open(str(self.path), "a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
        except OSError:
            pass
        deadline = time.time() + self.wait_seconds
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.handle = handle
                return
            except OSError:
                if time.time() >= deadline:
                    handle.close()
                    raise AdapterError(
                        "另一个彩票查询正在进行，等待超过 %s 秒；请稍后重试。" % int(self.wait_seconds)
                    )
                time.sleep(0.2)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False

    def release(self):
        handle = self.handle
        self.handle = None
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                handle.close()
            except OSError:
                pass


# ── 抓取页面：不依赖浏览器；直连优先，环境代理作为回退 ────────────────────
class _RequestsShim:
    """给原 get_data.py 用：替换它里面的 requests，注入 timeout 与代理回退。"""

    def get(self, url, headers=None, **kwargs):  # noqa: D401
        html = fetch_html(url)

        class _Response:
            status_code = 200
            text = html

        return _Response()


def _has_proxy_env():
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        if os.environ.get(key):
            return True
    return False


def fetch_html(url, logger=None):
    """抓取体彩页面。直连优先；如配置了代理环境变量，也尝试走环境代理。"""

    if requests is None:
        raise AdapterError("缺少 requests 库；请在用于运行彩票查询的 Python 中安装 requests（原爬虫也依赖它）。")
    modes = [False]
    if _has_proxy_env():
        modes.append(True)
    last_error = "未知错误"
    started = time.time()
    for attempt in range(FETCH_ATTEMPTS):
        for trust_env in modes:
            if time.time() - started > FETCH_BUDGET_SECONDS:
                raise PageUnavailable("抓取超时：%s" % last_error)
            session = requests.Session()
            try:
                session.trust_env = trust_env
                response = session.get(
                    url,
                    headers={"user-agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
                    timeout=REQUEST_TIMEOUT,
                )
                if response.status_code == 200 and len(response.text) > 1000:
                    return response.text
                last_error = "HTTP %s（内容长度 %s）" % (response.status_code, len(response.text))
            except Exception as exc:  # noqa: BLE001
                last_error = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            finally:
                try:
                    session.close()
                except Exception:
                    pass
        if attempt + 1 < FETCH_ATTEMPTS:
            time.sleep(0.8 * (attempt + 1))
    if logger is not None:
        logger("抓取失败：%s（%s）" % (url, last_error))
    raise PageUnavailable(last_error)


# ── 读取原始爬虫模块 ────────────────────────────────────────────────────
def _load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise AdapterError("无法加载模块：%s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_history(crawler_dir, sub):
    path = Path(crawler_dir) / sub / HISTORY_NAME
    if not path.exists():
        return [], False
    raw = path.read_bytes()
    return raw.decode(HISTORY_ENCODING, "replace").splitlines(), True


def _append_history(crawler_dir, sub, new_results):
    """仅追加新的结果（GBK + CRLF，与旧 main.py 写出的文件格式一致）。"""

    if not new_results:
        return
    path = Path(crawler_dir) / sub / HISTORY_NAME
    existing = b""
    if path.exists():
        existing = path.read_bytes()
    prefix = b"\r\n" if existing and not existing.endswith(b"\n") else b""
    payload = prefix + "".join(line + "\r\n\r\n" for line in new_results).encode(HISTORY_ENCODING, "replace")
    with open(str(path), "ab") as handle:
        handle.write(payload)


def _format_result(crawler_dir, sub, base_report, batch_no, lottery_num):
    """复刻旧 main.py 的中奖计算与拼行规则（保留末尾空格，保证旧脚本判定一致）。"""

    config = _load_module(
        Path(crawler_dir) / sub / "lottery_config.py",
        "hermione_lottery_config_%s_%s" % (sub, os.getpid()),
    )
    calc = _load_module(
        Path(crawler_dir) / sub / "calc_prize.py",
        "hermione_lottery_calc_%s_%s" % (sub, os.getpid()),
    )
    result = base_report
    if batch_no <= config.end_index_of_array_1:
        result += "  " + calc.calc_prize(config.default_array_1, lottery_num)
    if batch_no >= config.start_index_of_array_2:
        result += "  " + calc.calc_prize(config.default_array_2, lottery_num)
    return result


def _extract_batch_no(report):
    """从 '江苏 第26194期 开奖号码： ...' 中取期号，用于判断最新一期。"""

    import re

    match = re.search(r"第\s*(\d+)\s*期", report or "")
    return int(match.group(1)) if match else -1


def query_lottery(crawler_dir, sub, fetcher=None, logger=None):
    """抓取并解析一种彩票，返回 {new, latest_lines, all...}；页面不可用抛 PageUnavailable。"""

    path = Path(crawler_dir) / sub
    get_data_path = path / "get_data.py"
    if not get_data_path.is_file():
        raise PageUnavailable("找不到爬虫脚本：%s" % get_data_path)
    module = _load_module(get_data_path, "hermione_lottery_get_data_%s_%s" % (sub, os.getpid()))
    if fetcher is None:
        module.requests = _RequestsShim()
    else:
        class _Injected:
            def get(self, url, headers=None, **kwargs):
                html = fetcher(url)

                class _R:
                    status_code = 200
                    text = html

                return _R()

        module.requests = _Injected()
    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            data = module.get_data()
    except PageUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - 网络/解析异常都按页面不可用返回
        if logger is not None:
            logger("解析 %s 失败：%s: %s" % (sub, type(exc).__name__, str(exc)[:160]))
        raise PageUnavailable(str(exc))
    printed = captured.getvalue()
    reports = data.get("report") if isinstance(data, dict) else None
    batch_nos = data.get("batch_no") if isinstance(data, dict) else None
    lottery_nums = data.get("lottery_num") if isinstance(data, dict) else None
    if (
        not reports
        or not batch_nos
        or not lottery_nums
        or len(reports) != len(batch_nos)
        or len(reports) != len(lottery_nums)
        or "[ERROR]" in printed
    ):
        if logger is not None:
            logger("解析 %s 得到空/异常结果：%s" % (sub, printed.strip()[:160]))
        raise PageUnavailable("页面结构异常或没有读到开奖数据")

    history_lines, history_exists = _read_history(crawler_dir, sub)
    new_results = []
    formatted_all = []
    for index, base_report in enumerate(reports):
        formatted = _format_result(
            crawler_dir, sub, base_report, int(batch_nos[index]), lottery_nums[index]
        )
        formatted_all.append((int(batch_nos[index]), formatted))
        in_history = history_exists and any(base_report in line for line in history_lines if line.strip())
        if not history_exists or not in_history:
            new_results.append(formatted)
    latest = max(formatted_all, key=lambda item: item[0])[1] if formatted_all else ""
    return {
        "new": new_results,
        "latest": latest,
        "formatted": [item[1] for item in formatted_all],
    }


def query_all(crawler_dir=None, fetcher=None, logger=None):
    """查询两种彩票并生成统一结果；[新增] 只由共享 history.ini 判断并回写。"""

    crawler_dir = Path(crawler_dir) if crawler_dir is not None else BASE_DIR
    result_new = []
    result_latest = []
    unavailable = []
    with HistoryLock():
        for sub, name in LOTTERIES:
            try:
                outcome = query_lottery(crawler_dir, sub, fetcher=fetcher, logger=logger)
            except PageUnavailable as exc:
                if logger is not None:
                    logger("%s：%s（%s）" % (name, PAGE_UNAVAILABLE, str(exc)[:160]))
                unavailable.append({"lottery": sub, "name": name, "message": PAGE_UNAVAILABLE})
                continue
            if outcome["new"]:
                for line in outcome["new"]:
                    result_new.append({"lottery": sub, "name": name, "line": line})
                _append_history(crawler_dir, sub, outcome["new"])
            if outcome["latest"]:
                result_latest.append({"lottery": sub, "name": name, "line": outcome["latest"]})

    lines = []
    if result_new:
        lines.extend("[新增] " + item["line"] for item in result_new)
    elif result_latest:
        lines.extend(item["line"] for item in result_latest)
    if unavailable:
        if len(unavailable) == len(LOTTERIES):
            lines = [PAGE_UNAVAILABLE]
        else:
            for item in unavailable:
                lines.append("%s：%s" % (item["name"], PAGE_UNAVAILABLE))
    if result_new:
        status = "new"
    elif result_latest:
        status = "latest"
    else:
        status = "unavailable"
    message = "\n".join(lines) if lines else PAGE_UNAVAILABLE
    return {
        "ok": bool(result_new or result_latest),
        "status": status,
        "new": result_new,
        "latest": result_latest,
        "unavailable": unavailable,
        "message": message,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _build_parser():
    parser = argparse.ArgumentParser(description="Hermione 彩票查询适配器（复用原爬虫与共享 history.ini）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON（Hermione 使用）")
    parser.add_argument("--no-pause", action="store_true", help="兼容参数；本脚本本身不 pause")
    return parser


def main(argv=None):
    args = _build_parser().parse_args(argv)

    def log(message):
        # 诊断信息只写 stderr；手动运行（bat）的 stdout 只输出干净的结果/“体彩网页面不可用”。
        sys.stderr.write("[lottery] %s\n" % message)
        sys.stderr.flush()

    try:
        # 手动模式也不把重试/代理异常细节混进结果；JSON 模式保留 stderr 诊断供 Hermione 日志。
        result = query_all(logger=log if args.json else None)
    except AdapterError as exc:
        payload = {
            "ok": False,
            "status": "error",
            "new": [],
            "latest": [],
            "unavailable": [],
            "message": "彩票查询失败：%s" % str(exc),
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(payload["message"])
        return 2
    except Exception as exc:  # noqa: BLE001
        payload = {
            "ok": False,
            "status": "error",
            "new": [],
            "latest": [],
            "unavailable": [],
            "message": "彩票查询失败：%s: %s" % (type(exc).__name__, str(exc)[:160]),
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(payload["message"])
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(result["message"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
