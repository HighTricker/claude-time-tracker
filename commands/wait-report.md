---
description: 把计时插件记录的数据渲染成单文件 HTML 报告并在浏览器打开
---

请帮我生成一份「Claude 用时报告」HTML 文件：

1. 运行本插件自带的报告脚本，把本地数据库里的统计渲染成单文件 HTML，输出到**当前项目目录**，文件名用 `claude-用时报告.html`。脚本位于本插件的 `scripts/report.py`：
   - 优先执行：`python "${CLAUDE_PLUGIN_ROOT}/scripts/report.py" -o "claude-用时报告.html"`
   - 如果系统里没有 `python` 命令，改用 `python3` 重试。
2. 生成成功后，在默认浏览器中打开该 HTML 文件（Windows 用 `Invoke-Item`，macOS 用 `open`，Linux 用 `xdg-open`）。
3. 简要向我汇报本次统计的关键指标：统计区间、总等待时长、对话总数、工具调用次数。

说明：报告完全基于本地 `~/.claude/stats.db` 生成，不联网、不上传任何数据。
