-- 最耗时的工具 Top 10
-- 用法：sqlite3 ~/.claude/stats.db < queries/slowest_tools.sql
SELECT
    tool_name,
    COUNT(*)                       AS calls,
    SUM(duration_ms)               AS total_ms,
    SUM(duration_ms) / COUNT(*)    AS avg_ms
FROM tool_calls
WHERE duration_ms IS NOT NULL
GROUP BY tool_name
ORDER BY total_ms DESC
LIMIT 10;
