#!/usr/bin/env python3
"""UDS 请求的端到端往返延迟测量。

同一份脚本用于两种接法，靠 --iface 区分：

    direct   tester 与 ECU 同一条总线，中间没有网关
    gateway  tester 在 vcan0，can-gateway 把 0x7E0 转发到 vcan1 的 ECU

两次测量之差即网关引入的转发开销。默认请求 `3E 00`（TesterPresent），
ECU 回 `7E 00`，一问一答都是单帧，测量结果不含 ISO-TP 分段与流控。
`--payload` 只给 UDS 数据，单帧的 PCI 字节由脚本按长度补齐。

用法：

    ./measure_diag_latency.py --iface vcan1 --label direct
    ./measure_diag_latency.py --iface vcan0 --label gateway
    ./measure_diag_latency.py --iface vcan0 --label gateway --load-fps 1000

--load-fps 会在同一条总线上另起一个发送线程灌 0x180 周期帧，
用于观察网关在总线负载下的转发延迟。灌帧线程只发不收，不干扰测量循环。
"""

import argparse
import json
import statistics
import sys
import threading
import time

import can

DEFAULT_TX = 0x7E0
DEFAULT_RX = 0x7E8
DEFAULT_PAYLOAD = "3E00"
DEFAULT_TIMEOUT_MS = 200


def parse_can_id(text):
    return int(text, 16) if text.lower().startswith("0x") else int(text, 16)


def one_shot(bus, tx_id, rx_id, payload, timeout_s):
    """发一帧请求并等对应的响应帧，返回往返毫秒数；超时返回 None。

    收到的帧按 arbitration_id 过滤：总线上还有周期帧，网关的聚合上报
    也可能落在这个接口上，不能把任何一帧都当成响应。
    """
    msg = can.Message(arbitration_id=tx_id, data=payload, is_extended_id=False)
    t0 = time.perf_counter_ns()
    bus.send(msg)
    deadline = t0 + int(timeout_s * 1e9)
    while True:
        remaining = (deadline - time.perf_counter_ns()) / 1e9
        if remaining <= 0:
            return None
        frame = bus.recv(timeout=remaining)
        if frame is None:
            return None
        if frame.arbitration_id == rx_id:
            t1 = time.perf_counter_ns()
            return (t1 - t0) / 1e6


def summarize(samples):
    ordered = sorted(samples)
    n = len(ordered)

    def pct(p):
        if n == 0:
            return 0.0
        k = max(0, min(n - 1, int(round(p / 100.0 * (n - 1)))))
        return ordered[k]

    return {
        "count": n,
        "mean_ms": statistics.fmean(ordered) if n else 0.0,
        "p50_ms": pct(50),
        "p95_ms": pct(95),
        "p99_ms": pct(99),
        "min_ms": ordered[0] if n else 0.0,
        "max_ms": ordered[-1] if n else 0.0,
    }


class BackgroundLoad(threading.Thread):
    """按固定速率发送周期帧，模拟总线上的常规负载。"""

    def __init__(self, iface, can_id, fps, payload, interface="socketcan"):
        super().__init__(daemon=True)
        self.bus = can.Bus(interface=interface, channel=iface)
        self.msg = can.Message(arbitration_id=can_id, data=payload, is_extended_id=False)
        self.interval = 1.0 / fps
        self._stop_evt = threading.Event()
        self.sent = 0

    def run(self):
        next_at = time.perf_counter()
        while not self._stop_evt.is_set():
            self.bus.send(self.msg)
            self.sent += 1
            next_at += self.interval
            delay = next_at - time.perf_counter()
            if delay > 0:
                time.sleep(delay)

    def stop(self):
        self._stop_evt.set()


def main():
    ap = argparse.ArgumentParser(description="UDS 端到端延迟测量")
    ap.add_argument("--iface", default="vcan0", help="发送所在的接口")
    ap.add_argument("--bus", default="socketcan", help="python-can 接口类型，调试可用 virtual")
    ap.add_argument("--tx", default=hex(DEFAULT_TX), help="请求 ID")
    ap.add_argument("--rx", default=hex(DEFAULT_RX), help="响应 ID")
    ap.add_argument("--payload", default=DEFAULT_PAYLOAD, help="UDS 请求数据（hex），不含 ISO-TP 头与填充")
    ap.add_argument("--count", type=int, default=500, help="有效样本数")
    ap.add_argument("--warmup", type=int, default=20, help="预热次数，结果丢弃")
    ap.add_argument("--timeout-ms", type=int, default=DEFAULT_TIMEOUT_MS)
    ap.add_argument("--load-fps", type=int, default=0, help="背景负载速率（帧/秒），0 表示空载")
    ap.add_argument("--load-id", default="0x180", help="背景负载使用的 ID")
    ap.add_argument("--label", default="", help="结果标签，写进输出")
    ap.add_argument("--json", default="", help="把结果追加写入该 JSON 文件")
    args = ap.parse_args()

    tx_id = parse_can_id(args.tx)
    rx_id = parse_can_id(args.rx)
    load_id = parse_can_id(args.load_id)
    uds = bytes.fromhex(args.payload)
    if not uds or len(uds) > 7:
        print("--payload 是 UDS 数据，长度 1..7 字节，不含 ISO-TP 头", file=sys.stderr)
        return 2
    payload = bytes([len(uds)]) + uds
    timeout_s = args.timeout_ms / 1000.0

    try:
        bus = can.Bus(interface=args.bus, channel=args.iface)
    except OSError as exc:
        print(f"打开 {args.iface} 失败: {exc}", file=sys.stderr)
        return 2

    load = None
    if args.load_fps > 0:
        load = BackgroundLoad(
            args.iface,
            load_id,
            args.load_fps,
            bytes([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88]),
            interface=args.bus,
        )
        load.start()

    samples = []
    timeouts = 0
    load_actual_fps = 0
    load_started = time.perf_counter()
    try:
        total = args.warmup + args.count
        for i in range(total):
            rtt = one_shot(bus, tx_id, rx_id, payload, timeout_s)
            if i < args.warmup:
                continue
            if rtt is None:
                timeouts += 1
            else:
                samples.append(rtt)
    finally:
        if load is not None:
            load.stop()
            load.join(timeout=1.0)
            elapsed = time.perf_counter() - load_started
            load_actual_fps = round(load.sent / elapsed) if elapsed > 0 else 0
        bus.shutdown()

    stats = summarize(samples)
    result = {
        "label": args.label,
        "iface": args.iface,
        "payload": args.payload.upper(),
        "load_fps": args.load_fps,
        "load_actual_fps": load_actual_fps,
        "requested": args.count,
        "timeouts": timeouts,
        **{k: round(v, 3) for k, v in stats.items()},
    }

    print(f"{'label':<12} {result['label']}")
    print(f"{'iface':<12} {result['iface']}")
    print(f"{'payload':<12} {result['payload']}   (tx {args.tx} / rx {args.rx})")
    print(f"{'load':<12} 目标 {result['load_fps']} fps / 实际 {load_actual_fps} fps")
    print(f"{'samples':<12} {stats['count']} ok / {timeouts} timeout")
    if stats["count"]:
        print()
        print(f"{'mean':<12} {stats['mean_ms']:.3f} ms")
        print(f"{'p50':<12} {stats['p50_ms']:.3f} ms")
        print(f"{'p95':<12} {stats['p95_ms']:.3f} ms")
        print(f"{'p99':<12} {stats['p99_ms']:.3f} ms")
        print(f"{'min':<12} {stats['min_ms']:.3f} ms")
        print(f"{'max':<12} {stats['max_ms']:.3f} ms")

    if args.json:
        with open(args.json, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(result, ensure_ascii=False) + "\n")

    return 0 if stats["count"] else 1


if __name__ == "__main__":
    sys.exit(main())
