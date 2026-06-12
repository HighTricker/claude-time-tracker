-- 每日等待时长汇总（最近 30 天）
-- 用法：sqlite3 ~/.claude/stats.db < queries/daily_summary.sql
SELECT
    substr(start_ts, 1, 10)                  AS day,
    COUNT(*)                                 AS prompts,
    printf('%02d:%02d:%02d',
           SUM(duration_ms) / 3600000,
           SUM(duration_ms) / 60000 % 60,
           SUM(duration_ms) / 1000 % 60)     AS total_wait
FROM prompts
WHERE duration_ms IS NOT NULL
GROUP BY day
ORDER BY day DESC
LIMIT 30;
