# Claude 计时插件 · claude-time-tracker

> 一个 Claude Code 官方插件：静默记录你**等待 Claude 回复的总时长**，写进本地 SQLite。
> 零第三方依赖 · 无网络 · 无后台服务 · 跨平台（Windows / macOS / Linux）。

挂在 Claude Code 的 7 类 hook 事件上，把「从你按下回车，到 Claude 本轮回答结束」之间流走的时间，连同工具调用耗时、权限审批次数一起记录下来。全程透明，不打扰主流程；出任何错都静默退出，绝不阻塞 Claude Code。

---

## 安装

本仓库本身就是一个 Claude Code marketplace。在 Claude Code 里执行两条命令：

```text
/plugin marketplace add HighTricker/claude-time-tracker
/plugin install claude-time-tracker@hightricker
```

启用后即时生效（无需手动改 `settings.json`）。之后正常使用 Claude Code 即可，插件在后台静默记录。

> **前置要求**：本机装有 **Python 3** 且 `python` 命令在 PATH 中。
> macOS / 部分 Linux 上若 `python` 不存在、只有 `python3`，见下方[跨平台说明](#关于-python--python3)。

---

## 生成 HTML 报告

数据平时只是安静地存在本地数据库里。想看可视化报告时，用插件自带的 slash 命令：

```text
/wait-report
```

它会调用插件内置的 `scripts/report.py`，把统计渲染成一个**单文件 HTML**（输出到当前项目目录），并自动打开。

也可以手动运行：

```bash
python "<插件目录>/scripts/report.py" -o claude-用时报告.html
# 插件目录通常在 ~/.claude/plugins/ 下；report.py 默认读取 ~/.claude/stats.db
```

报告内容包括：总等待时长、对话数与完成率、每日趋势、活跃时段、按项目/工具的耗时分布等。**完全离线生成，不联网、不上传。**

---

## 数据与隐私

- 数据库位置：`~/.claude/stats.db`（SQLite，WAL 模式，支持多个 Claude Code 实例并发写）。
- 想换位置：设环境变量 `WAIT_TRACKER_DB=<路径>`。
- **数据只在你本机**，插件不发起任何网络请求、不上传、无遥测。
- 只记录 prompt 文本的前 2000 字符、工具输入的前 500 字符做预览，便于你自己回看；这些同样只存本地。

### 数据库结构（schema 即契约）

| 表 | 一行代表 | 关键字段 |
|---|---|---|
| `prompts` | 一轮对话 | 单次等待时长 `duration_ms`、状态、工作目录、prompt 预览 |
| `tool_calls` | 一次工具调用 | 工具名、耗时、成功/失败 |
| `approvals` | 一次权限审批 | 会话、时间、工作目录 |

`queries/` 下另附 3 个现成 SQL（每日汇总 / 按项目聚合 / 最耗时工具），可直接喂给 `sqlite3`。

---

## 记录哪些事件

| Hook 事件 | 动作 |
|---|---|
| `UserPromptSubmit` | 新建一条 running 的对话记录 |
| `PreToolUse` | 新建一条 running 的工具调用记录 |
| `PostToolUse` / `PostToolUseFailure` | 回填工具调用为 completed / failed |
| `Notification`（`permission_prompt`） | 记一次权限审批 |
| `Stop` / `StopFailure` | 回填对话为 completed / failed |

> 注：用 `Ctrl+C` 中断的对话不会触发结束事件，会留下一条 `running` 孤儿记录——属正常现象，不影响其它统计。

---

## 关于 python / python3

插件的 hook 命令统一用 `python`（Windows 上 Python 一般注册为该名）。如果你在 macOS / Linux 上只有 `python3`：

- 最简单：装一个 `python` 指向 python3 的别名（如 Ubuntu 的 `python-is-python3` 包）；
- 或者安装插件后，在 `~/.claude/plugins/.../hooks/hooks.json` 里把 `python` 改成 `python3`。

`/wait-report` 命令已内置「`python` 不行就退 `python3`」的兜底逻辑。

---

## 卸载

```text
/plugin uninstall claude-time-tracker@hightricker
```

移除插件与其 hook。数据库 `~/.claude/stats.db` **不会被删除**——如需清除请手动删除该文件。

---

## 工作原理（一句话）

每次 hook 触发都是一次独立的脚本启动：读 stdin 的事件 JSON → 写 SQLite → 退出。不常驻、不持长连接，事件之间靠 `session_id` 与 `tool_use_id` 在 SQL 里配对。逻辑控制在几十毫秒内完成。

## License

[MIT](./LICENSE) © HighTricker
