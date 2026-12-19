# LotteryCrawler · Hermione 适配说明

这里保留原来的江苏 7 位数 / 全国 7 星彩爬虫（`jiangsu/`、`national/`、`main.bat`、`fix_cache.bat`）。
新增的 `hermione_lottery.py` 是给 Hermione「扩展任务 → 彩票查询」用的适配器，**不修改原来的
`main.py` / `get_data.py` / `main.bat`**。

## 手动调用

- **`All_in_one.bat`**：现在直接运行新版适配器（只开一个命令行窗口，**不打开浏览器**、不弹两个
  bat 窗口、不需要 `sleep` 命令）。输出本次结果后停住等你看；双击或在命令行运行都可以。
  - 命令行自动化/不想停顿：`All_in_one.bat --no-pause`。
  - 如果 `python` 不在 PATH，会回退尝试本机已知的 Python 3.13 / 3.6 路径；需要该 Python 装有 `requests`。
- **`All_in_one_legacy.bat`**：保留原来的流程（`fix_cache.bat` 开浏览器 + 两个 `main.bat` 窗口），
  仅作为旧入口保留；原来的 `jiangsu/main.bat`、`national/main.bat` 仍可分别手动调用。
- 原来的 `main.py` 直接调用也仍然可用（它读写各自子目录里的 `history.ini`）。

## [新增] 标记是共享的

两种彩票各自的历史记录都在原来的 `jiangsu/history.ini`、`national/history.ini`（GBK 编码），
**所有入口共用这一份文件**：

- Hermione 定时查询；
- Hermione 页面里「彩票查询」任务的「立即查询」按钮；
- 手动运行 `All_in_one.bat` / legacy 脚本 / 原来的 `main.bat`。

适配器不会另存“已见/未读”标记；它按与旧 `main.py` 相同的规则，对比 `history.ini` 里的
“江苏/全国 + 期号 + 开奖号码”判断哪些是 `[新增]`，然后把新增结果按原格式追加回 `history.ini`
（GBK + CRLF，中奖计算仍用原来的 `calc_prize.py` 与自选号码）。因此：

- 任意一种方式先跑过，其他方式就不会把同一期再次当作 `[新增]`；
- 都没有新增时，适配器返回两种彩票各自最新的一期结果；
- 周四只有一个品种开奖时，只有开奖的那个品种会出现 `[新增]`，另一个保持无新增是正常的。

## Hermione 调用方式

Hermione 通过本机子进程调用（不联网查询、不占用端口）：

```text
python hermione_lottery.py --json --no-pause
```

输出一行 JSON，含 `status`（`new` / `latest` / `unavailable` / `error`）、`new`、`latest`、
`unavailable`、`message`。`--no-pause` 仅为兼容旧 bat 的占位参数；适配器本身不 pause、不弹窗。
默认目录就是脚本所在目录；可用环境变量 `HERMIONE_LOTTERY_CRAWLER_DIR` 临时指向另一份副本
（Hermione 测试/走查时用来避免动到正式的 `history.ini`）。

页面无法访问或页面结构异常时，按约定返回 **“体彩网页面不可用”**（不会伪造号码）；这种情况下
Hermione 会把它作为查询结果推送/展示，而不是当作新的开奖。抓取会直连优先、必要时回退环境代理，
带超时与重试；**不再依赖先打开浏览器**。

## 依赖

- Python 3.6+（Hermione 用当前 Python 3.13；`All_in_one.bat` 优先用 PATH 里的 `python`）；
- `requests`（原爬虫本身就依赖；Hermione 只负责调用本脚本，不自行联网）。

运行期间会在系统临时目录创建 `hermione_lottery_*.lock` 文件锁，让定时/手动/手动 bat 的查询
排队执行，避免两个查询同时把同一期都报成 `[新增]`；正常退出后自动释放。
