#!/usr/bin/env bash
# 起一条长跑链路（节点 + 网关 + broker），给上位机 / candump / mosquitto_sub 观察用。
#
# demo 是批处理判据：跑完就退出，过程中看不到东西。这个脚本只负责把链路
# 挂在后台不动，Ctrl-C 收工，观察交给别的终端。
#
#   bash tools/run_live.sh              # 节点在 vcan1，tester 侧 vcan0
#   IFACE=vcan0 bash tools/run_live.sh  # 换节点接口
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
TOP=$(dirname "$HERE")
WORK=$(dirname "$TOP")

NODE=${NODE:-$WORK/can-node/node}
GW=${GW:-$WORK/can-gateway/gateway}
CONF=${CONF:-$WORK/can-gateway/examples/system.conf}
IFACE=${IFACE:-vcan1}
TESTER=${TESTER:-vcan0}
PORT=${PORT:-1883}
SECONDS_NODE=${SECONDS_NODE:-14400}

TMP="$WORK/.tmp"
mkdir -p "$TMP"
NODE_LOG="$TMP/live-node.log"
GW_LOG="$TMP/live-gateway.log"
BROKER_LOG="$TMP/live-broker.log"

for iface in "$IFACE" "$TESTER"; do
    ip link show "$iface" >/dev/null 2>&1 || {
        echo "缺少接口 $iface。宿主机执行：" >&2
        echo "  sudo modprobe vcan && sudo ip link add dev vcan0 type vcan" >&2
        echo "  sudo ip link add dev vcan1 type vcan" >&2
        echo "  sudo ip link set up vcan0 && sudo ip link set up vcan1" >&2
        exit 1
    }
done

for bin in "$NODE" "$GW"; do
    [ -x "$bin" ] || { echo "缺少 $bin，先在对应仓库执行 make" >&2; exit 1; }
done

port_open() {
    /usr/bin/python3 - "$PORT" <<'PY'
import socket, sys
try:
    socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=0.5).close()
    sys.exit(0)
except OSError:
    sys.exit(1)
PY
}

pids=()
cleanup() {
    for p in "${pids[@]:-}"; do
        [ -n "$p" ] && kill "$p" 2>/dev/null || true
    done
    wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

if port_open; then
    echo "broker : 已在 127.0.0.1:$PORT 运行（不是本脚本起的，退出时不动它）"
elif command -v mosquitto >/dev/null 2>&1; then
    mosquitto -p "$PORT" >"$BROKER_LOG" 2>&1 &
    pids+=($!)
    sleep 0.5
    echo "broker : 已启动 mosquitto（日志 $BROKER_LOG）"
else
    echo "broker : 127.0.0.1:$PORT 没有服务且未安装 mosquitto，MQTT 那一侧会空" >&2
fi

"$NODE" --if "$IFACE" --seconds "$SECONDS_NODE" >"$NODE_LOG" 2>&1 &
pids+=($!)
NODE_PID=$!

"$GW" --config "$CONF" --stats 5 >"$GW_LOG" 2>&1 &
pids+=($!)
GW_PID=$!

sleep 1.2

if ! kill -0 "$NODE_PID" 2>/dev/null; then
    echo "节点启动即退出，见 $NODE_LOG" >&2
    tail -5 "$NODE_LOG" >&2 || true
    exit 1
fi
if ! kill -0 "$GW_PID" 2>/dev/null; then
    echo "网关启动即退出，见 $GW_LOG" >&2
    tail -5 "$GW_LOG" >&2 || true
    exit 1
fi

cat <<EOF

链路已起，Ctrl-C 结束。

  节点   pid $NODE_PID  接口 $IFACE       日志 $NODE_LOG
  网关   pid $GW_PID    $TESTER ⇄ $IFACE   日志 $GW_LOG

另开终端观察：

  原始帧（节点在 $IFACE 上，20 ms 一帧，先过滤再看）
      candump -ta $IFACE | grep -E "180|181"

  网关聚合后的 JSON（每条带 n = 窗口内帧数）
      mosquitto_sub -h 127.0.0.1 -t gw/can -v

  图形界面
      cd $WORK/can-studio && ./studio.py
      左侧「报文监视」→ 数据源选「CAN 接口」或「网关 MQTT」→ 点「开始」

EOF
wait "$NODE_PID" || true
