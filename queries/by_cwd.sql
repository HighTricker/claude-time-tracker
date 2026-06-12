-- 按工作目录聚合等待时长
-- 用法：sqlite3 ~/.claude/stats.db < queries/by_cwd.sql
SELECT
    cwd,
    COUNT(*)                                 AS prompts,
    printf('%02d:%02d:%02d',
           SUM(duration_ms) / 3600000,
           SUM(duration_ms) / 60000 % 60,
           SUM(duration_ms) / 1000 % 60)     AS total_wait
FROM prompts
WHERE duration_ms IS NOT NULL
GROUP BY cwd
ORDER BY SUM(duration_ms) DESC;
