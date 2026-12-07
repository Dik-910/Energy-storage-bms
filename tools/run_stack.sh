#!/usr/bin/env bash
# 起一条最小链路（ECU + 网关），测量诊断请求的往返延迟。
#
# 三次测量共用同一个 ECU 进程：
#   direct    tester 在 vcan1，直连 ECU
#   gateway   tester 在 vcan0，经网关转发
#   loaded    同 gateway，另在 vcan0 灌 1000 fps 无关流量
#
# 后台进程必须与测量在同一个进程组里起停，脚本退出时统一回收。
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
TOP=$(dirname "$HERE")
WORK=$(dirname "$TOP")

PY=${PY:-/usr/bin/python3}
export PYTHONPATH="$WORK/.pylibs${PYTHONPATH:+:$PYTHONPATH}"

MEASURE="$HERE/measure_diag_latency.py"
TMP="$WORK/.tmp"
mkdir -p "$TMP"

OUT=${OUT:-$TMP/metrics.jsonl}
ECU_LOG="$TMP/ecu-server.log"
GW_LOG="$TMP/gateway.log"

for iface in vcan0 vcan1; do
    if ! ip link show "$iface" >/dev/null 2>&1; then
        cat >&2 <<EOF
缺少接口 $iface。在宿主机执行：

  sudo modprobe vcan
  sudo ip link add dev vcan0 type vcan
  sudo ip link add dev vcan1 type vcan
  sudo ip link set up vcan0 && sudo ip link set up vcan1
EOF
        exit 1
    fi
done

for bin in "$WORK/can-node/ecu-server" "$WORK/can-gateway/gateway"; do
    if [ ! -x "$bin" ]; then
        echo "缺少 $bin，先在对应仓库执行 make" >&2
        exit 1
    fi
done

pids=()
cleanup() {
    for p in "${pids[@]:-}"; do
        [ -n "$p" ] && kill "$p" 2>/dev/null || true
    done
}
trap cleanup EXIT INT TERM

wait_for_ecu() {
    for _ in $(seq 1 40); do
        if "$PY" "$MEASURE" --iface vcan1 --count 1 --warmup 0 \
                --timeout-ms 100 >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.1
    done
    echo "ECU 在 vcan1 上没有响应，日志：$ECU_LOG" >&2
    tail -5 "$ECU_LOG" >&2 || true
    return 1
}

echo "== 启动 ECU (vcan1) =="
"$WORK/can-node/ecu-server" --if vcan1 --seconds 300 \
    --nvm "$TMP/ecu-nvm.bin" >"$ECU_LOG" 2>&1 &
pids+=($!)
wait_for_ecu
echo "   就绪"

echo
echo "== direct：tester 直连 vcan1 =="
"$PY" "$MEASURE" --iface vcan1 --label direct --count 500 --json "$OUT"

echo
echo "== 启动网关（vcan0 -> vcan1）=="
"$WORK/can-gateway/gateway" --config "$WORK/can-gateway/examples/system.conf" \
    --stats 0 >"$GW_LOG" 2>&1 &
pids+=($!)
sleep 0.5

echo
echo "== gateway：tester 在 vcan0，经网关转发 =="
"$PY" "$MEASURE" --iface vcan0 --label gateway --count 500 --json "$OUT"

echo
echo "== loaded：vcan0 另灌 1000 fps =="
"$PY" "$MEASURE" --iface vcan0 --label loaded --count 500 --load-fps 1000 --json "$OUT"

echo
echo "结果已追加到 $OUT"
