#!/bin/bash
# 定时发布入口（供 cron 调用）
export PATH="/www/server/nodejs/v22.23.5/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
cd /root/douyin-bot || exit 1

mkdir -p logs

# 防并发：已有实例在跑就直接退出
exec 9>/tmp/douyin-bot.lock
flock -n 9 || { echo "$(date '+%F %T') 另一实例运行中，跳过" >> logs/skipped.log; exit 0; }

LOG="logs/$(date +%Y%m%d_%H%M).log"
if [ -t 1 ]; then echo "=== start $(date '+%F %T') ===" | tee -a "$LOG"; else echo "=== start $(date '+%F %T') ===" >> "$LOG"; fi

# 让本次任务跑在独立进程组里：超时或结束时整组终止，
# 避免 xvfb-run/node/chrome 残留进程继续运行或占着后面的运行锁。
set -m
# 手动在终端运行时（stdout 是终端）用 tee 同时写日志并实时输出；cron 下仍只写文件
if [ -t 1 ]; then
  xvfb-run -a node src/publish.js "$@" </dev/null > >(tee -a "$LOG") 2>&1 9>&- &
else
  xvfb-run -a node src/publish.js "$@" </dev/null >> "$LOG" 2>&1 9>&- &
fi
CHILD=$!

# 看门狗：15 分钟内没结束就终止整个进程组（30 秒后强杀）
# 启动前先关掉锁 fd，避免看门狗里的 sleep 子进程继承锁。
( exec 9>&-
  sleep 900
  echo "$(date '+%F %T') 运行超时，终止进程组 $CHILD" >> "$LOG"
  kill -TERM -"$CHILD" 2>/dev/null
  sleep 30
  kill -KILL -"$CHILD" 2>/dev/null
) &
WATCH=$!
set +m

wait "$CHILD"
RC=$?

kill -TERM -"$WATCH" 2>/dev/null
wait "$WATCH" 2>/dev/null

# 正常结束后也清理可能遗留的子孙进程（例如未退干净的 chrome）
kill -TERM -"$CHILD" 2>/dev/null
sleep 1
kill -KILL -"$CHILD" 2>/dev/null

if [ -t 1 ]; then echo "=== end $(date '+%F %T') rc=$RC ===" | tee -a "$LOG"; else echo "=== end $(date '+%F %T') rc=$RC ===" >> "$LOG"; fi
# 只保留最近 30 个日志
ls -t logs/*.log 2>/dev/null | tail -n +31 | xargs -r rm -f
# 只保留最近 50 个视频
ls -t videos/*.mp4 2>/dev/null | tail -n +51 | xargs -r rm -f
exit $RC
