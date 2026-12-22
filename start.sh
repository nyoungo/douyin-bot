#!/bin/bash
# 启动登录/远程控制服务 (端口 8890)
cd /root/douyin-bot
setsid nohup xvfb-run -a node src/login.js 8890 > /root/douyin-bot/login.log 2>&1 < /dev/null &
exit 0
