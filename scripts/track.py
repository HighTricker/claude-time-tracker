#!/usr/bin/env python3
"""
Claude 计时插件 —— 统一 hook 处理脚本。

挂载到 Claude Code 的 7 类 hook 事件，按 stdin JSON 的 hook_event_name
分发，把"用户等待 Claude 的时长"写入 SQLite。

铁律：任何异常静默 exit(0)；绝不向 stdout 写内容；零第三方依赖；单文件无状态。

数据库默认写入 ~/.claude/stats.db（环境变量 WAIT_TRACKER_DB 可覆盖）。
作为 Claude Code 插件运行时，由 hooks/hooks.json 经 ${CLAUDE_PLUGIN_ROOT} 调用本脚本。
"""
import json
import os
import sqlite3
import sys
import time
from pathlib import Path


# --------------------------------------------------------------------------
# 数据库
# --------------------------------------------------------------------------
def get_db_path() -> Path:
    """数据库路径。默认 ~/.claude/stats.db；环境变量 WAIT_TRACKER_DB 可覆盖（便于测试）。"""
    override = os.environ.get("WAIT_TRACKER_DB")
    if override:
        return Path(override)
    return Path.home() / ".claude" / "stats.db"


def connect() -> sqlite3.Connection:
    """打开连接并启用 WAL + busy_timeout，支持多个 Claude Code 实例并发写。"""
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _create_tables(conn: sqlite3.Connection) -> None:
    """在给定连接上建三张表（幂等）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS prompts (
            session_id     TEXT,
            start_ts       TEXT,
            start_ns       INTEGER,
            end_ns         INTEGER,
            duration_ms    INTEGER,
            cwd            TEXT,
            prompt_preview TEXT,
            status         TEXT,
            failure_reason TEXT,
            PRIMARY KEY (session_id, start_ns)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tool_calls (
            session_id         TEXT,
            prompt_start_ns    INTEGER,
            tool_use_id        TEXT,
            start_ns           INTEGER,
            end_ns             INTEGER,
            duration_ms        INTEGER,
            tool_name          TEXT,
            tool_input_preview TEXT,
            status             TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS approvals (
            session_id TEXT,
            start_ns   INTEGER,
            cwd        TEXT
        )
        """
    )


def init_db() -> None:
    """创建数据库与三张表（幂等）。供独立初始化与测试调用。"""
    conn = connect()
    try:
        _create_tables(conn)
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# 事件处理器 —— 步骤 6-10 逐个实现，当前为空壳
# --------------------------------------------------------------------------
def handle_user_prompt_submit(event: dict, conn: sqlite3.Connection) -> None:
    """步骤 6：用户提交 prompt —— 在 prompts 表插入一条 status='running' 记录。"""
    prompt = event.get("prompt") or ""
    conn.execute(
        """
        INSERT OR IGNORE INTO prompts
            (session_id, start_ts, start_ns, cwd, prompt_preview, status)
        VALUES (?, ?, ?, ?, ?, 'running')
        """,
        (
            event.get("session_id", ""),
            time.strftime("%Y-%m-%dT%H:%M:%S"),
            time.time_ns(),
            event.get("cwd", ""),
            prompt[:2000],
        ),
    )


def handle_pre_tool_use(event: dict, conn: sqlite3.Connection) -> None:
    """步骤 8：工具调用前 —— 在 tool_calls 表插入一条 status='running' 记录。"""
    session_id = event.get("session_id", "")
    # 关联到当前 session 最近一条 running prompt
    row = conn.execute(
        "SELECT start_ns FROM prompts "
        "WHERE session_id=? AND status='running' "
        "ORDER BY start_ns DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    prompt_start_ns = row[0] if row else None

    tool_input = event.get("tool_input")
    if tool_input is None:
        tool_input_preview = ""
    else:
        tool_input_preview = json.dumps(tool_input, ensure_ascii=False)[:500]

    conn.execute(
        """
        INSERT INTO tool_calls
            (session_id, prompt_start_ns, tool_use_id, start_ns,
             tool_name, tool_input_preview, status)
        VALUES (?, ?, ?, ?, ?, ?, 'running')
        """,
        (
            session_id,
            prompt_start_ns,
            event.get("tool_use_id", ""),
            time.time_ns(),
            event.get("tool_name", ""),
            tool_input_preview,
        ),
    )


def _finish_tool_call(event: dict, conn: sqlite3.Connection, status: str) -> None:
    """回填 tool_calls 记录。PostToolUse / PostToolUseFailure 共用。

    优先用 tool_use_id 精确配对（支持并行同名工具）；若该字段缺失或配不上，
    退化到 session_id + tool_name + 最近一条 end_ns 为空的记录。
    """
    end_ns = time.time_ns()
    tool_use_id = event.get("tool_use_id") or ""
    session_id = event.get("session_id", "")

    row = None
    if tool_use_id:
        row = conn.execute(
            "SELECT rowid, start_ns FROM tool_calls "
            "WHERE tool_use_id=? AND end_ns IS NULL "
            "ORDER BY start_ns DESC LIMIT 1",
            (tool_use_id,),
        ).fetchone()
    if row is None:
        # 兜底：tool_use_id 缺失或未配上 → 按 session_id + tool_name 取最近未完成记录
        row = conn.execute(
            "SELECT rowid, start_ns FROM tool_calls "
            "WHERE session_id=? AND tool_name=? AND end_ns IS NULL "
            "ORDER BY start_ns DESC LIMIT 1",
            (session_id, event.get("tool_name", "")),
        ).fetchone()
    if row is None:
        return  # 找不到对应的 PreToolUse 记录，静默跳过

    rowid, start_ns = row
    duration_ms = (end_ns - start_ns) // 1_000_000
    conn.execute(
        "UPDATE tool_calls SET end_ns=?, duration_ms=?, status=? WHERE rowid=?",
        (end_ns, duration_ms, status, rowid),
    )


def handle_post_tool_use(event: dict, conn: sqlite3.Connection) -> None:
    """步骤 9：工具调用成功 —— 回填 tool_calls，status='completed'。"""
    _finish_tool_call(event, conn, "completed")


def handle_post_tool_use_failure(event: dict, conn: sqlite3.Connection) -> None:
    """步骤 9：工具调用失败 —— 回填 tool_calls，status='failed'。"""
    _finish_tool_call(event, conn, "failed")


def handle_notification(event: dict, conn: sqlite3.Connection) -> None:
    """步骤 10：权限审批弹出 —— 在 approvals 表插入一条记录。

    settings.json 用 matcher='permission_prompt' 过滤，只有权限审批通知
    才会触发本 handler，因此直接插入即可。
    """
    conn.execute(
        "INSERT INTO approvals (session_id, start_ns, cwd) VALUES (?, ?, ?)",
        (event.get("session_id", ""), time.time_ns(), event.get("cwd", "")),
    )


def _finish_prompt(
    event: dict, conn: sqlite3.Connection, status: str, failure_reason=None
) -> None:
    """回填 prompts 表中该 session 最近一条 running 记录。Stop / StopFailure 共用。"""
    session_id = event.get("session_id", "")
    row = conn.execute(
        "SELECT start_ns FROM prompts "
        "WHERE session_id=? AND status='running' "
        "ORDER BY start_ns DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if row is None:
        return  # 无对应 running 记录（Ctrl+C 孤儿、重复 Stop 等），静默跳过
    start_ns = row[0]
    end_ns = time.time_ns()
    duration_ms = (end_ns - start_ns) // 1_000_000
    conn.execute(
        "UPDATE prompts SET end_ns=?, duration_ms=?, status=?, failure_reason=? "
        "WHERE session_id=? AND start_ns=?",
        (end_ns, duration_ms, status, failure_reason, session_id, start_ns),
    )


def handle_stop(event: dict, conn: sqlite3.Connection) -> None:
    """步骤 7：Claude 正常结束本轮 —— 回填 prompts，status='completed'。"""
    _finish_prompt(event, conn, "completed")


def handle_stop_failure(event: dict, conn: sqlite3.Connection) -> None:
    """步骤 7：因 API 错误结束本轮 —— 回填 prompts，status='failed' 并记失败原因。

    StopFailure 输入里失败类型字段名官方文档未明示，防御性地从多个候选字段
    取值，取不到记 'unknown'（步骤 17 真实联调时校正）。
    """
    reason = (
        event.get("error_type")
        or event.get("reason")
        or event.get("error")
        or event.get("failure_reason")
        or event.get("matcher")
        or "unknown"
    )
    _finish_prompt(event, conn, "failed", failure_reason=reason)


EVENT_HANDLERS = {
    "UserPromptSubmit": handle_user_prompt_submit,
    "PreToolUse": handle_pre_tool_use,
    "PostToolUse": handle_post_tool_use,
    "PostToolUseFailure": handle_post_tool_use_failure,
    "Notification": handle_notification,
    "Stop": handle_stop,
    "StopFailure": handle_stop_failure,
}


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def _apply_event(handler, event: dict, attempts: int = 12) -> None:
    """执行 handler 的数据库写入，遇 SQLite 错误时退避重试。

    多个 Claude Code 实例并发触发 hook 时，在 WAL + busy_timeout 之外再加
    一层应用级重试。connect() 内的 PRAGMA 在并发首次建库时也可能抛锁错误，
    因此连接的获取必须一并纳入重试范围。
    """
    for i in range(attempts):
        conn = None
        try:
            conn = connect()
            _create_tables(conn)
            handler(event, conn)
            conn.commit()
            return
        except sqlite3.Error:
            if conn is not None:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            if i == attempts - 1:
                raise  # 重试用尽仍失败，交给顶层静默吞掉
            time.sleep(0.05 * (i + 1))  # 线性退避
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass


def _log_error() -> None:
    """把当前异常追加到 debug 日志，尽力而为；再失败也不影响退出。"""
    try:
        import traceback

        log_path = get_db_path().parent / "wait-tracker-error.log"
        with log_path.open("a", encoding="utf-8", errors="replace") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S") + "\n")
            f.write(traceback.format_exc())
            f.write("\n")
    except Exception:
        pass  # 连日志都写不了也无所谓，绝不影响主流程


def main() -> None:
    """读取 stdin 的事件 JSON，按 hook_event_name 分发到对应处理器。"""
    # Windows 上 sys.stdin 默认用系统 ANSI 编码（中文系统为 GBK），无法解码
    # Claude Code 发来的 UTF-8 JSON。必须读原始字节、再显式按 UTF-8 解码。
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    if not raw.strip():
        return  # 空输入，静默退出

    event = json.loads(raw)
    if not isinstance(event, dict):
        return  # JSON 合法但不是对象（裸数组 / 数字 / 字符串），静默忽略

    handler = EVENT_HANDLERS.get(event.get("hook_event_name"))
    if handler is None:
        return  # 未知或未监听的事件，静默忽略

    _apply_event(handler, event)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # 铁律：任何异常都静默吞掉，绝不抛出、绝不阻塞 Claude Code 主流程
        _log_error()
    sys.exit(0)
