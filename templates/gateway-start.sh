#!/bin/bash
# Hermes Gateway 启动脚本（tmux 后台）
# 适用于 WSL + Telegram polling 模式
# 用法: bash templates/gateway-start.sh [start|stop|restart|logs|status]

TMUX_SESSION="hermes-gateway"
LOG_FILE="$HOME/.hermes/logs/gateway.log"

mkdir -p "$(dirname "$LOG_FILE")"

start() {
  if tmux has-session -t "$TMUX_SESSION" 2>/dev/null; then
    echo "Gateway already running in tmux session '$TMUX_SESSION'"
    return 0
  fi

  echo "Starting Hermes Gateway in tmux session '$TMUX_SESSION'..."
  tmux new-session -d -s "$TMUX_SESSION" \
    "hermes gateway run 2>&1 | tee '$LOG_FILE'"

  sleep 2
  hermes gateway status
}

stop() {
  echo "Stopping gateway (tmux session '$TMUX_SESSION')..."
  tmux kill-session -t "$TMUX_SESSION" 2>/dev/null
  echo "Stopped."
}

restart() {
  stop
  sleep 1
  start
}

logs() {
  tail -f "$LOG_FILE"
}

status() {
  hermes gateway status
  echo "---"
  echo "Tmux session:"
  tmux has-session -t "$TMUX_SESSION" 2>/dev/null \
    && echo "  ✓ $TMUX_SESSION running" \
    || echo "  ✗ $TMUX_SESSION not found"
  echo "---"
  echo "Recent log lines:"
  tail -5 "$LOG_FILE" 2>/dev/null || echo "  (no log yet)"
}

case "${1:-status}" in
  start)   start   ;;
  stop)    stop    ;;
  restart) restart ;;
  logs)    logs    ;;
  status)  status  ;;
  *)
    echo "Usage: $0 {start|stop|restart|logs|status}"
    exit 1
    ;;
esac
