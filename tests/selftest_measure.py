"""测量脚本的自测：用 python-can 的 virtual 接口跑一次完整往返。

不依赖 vcan，也不依赖真实 CAN 硬件，CI 里可直接执行。
virtual 接口在同一进程内广播，因此模拟 ECU 与 tester 都要用同一个 channel 名。
"""

import os
import sys
import threading

import can

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from measure_diag_latency import one_shot, summarize  # noqa: E402

CHANNEL = "selftest"
TX_ID = 0x7E0
RX_ID = 0x7E8


def ecu_loop(stop):
    """最小 ECU：收到 3E 00 就回 7E 00，其余忽略。"""
    bus = can.Bus(interface="virtual", channel=CHANNEL)

    while not stop.is_set():
        frame = bus.recv(0.2)
        if frame is None:
            continue
        if frame.arbitration_id == TX_ID:
            bus.send(
                can.Message(
                    arbitration_id=RX_ID,
                    data=bytes([0x02, 0x7E, 0x00]),
                    is_extended_id=False,
                )
            )

    bus.shutdown()


def main():
    stop = threading.Event()
    ecu = threading.Thread(target=ecu_loop, args=(stop,), daemon=True)
    ecu.start()

    tester = can.Bus(interface="virtual", channel=CHANNEL)
    samples = []
    timeouts = 0

    for i in range(120):
        rtt = one_shot(tester, TX_ID, RX_ID, bytes.fromhex("3E00"), 0.2)
        if i < 20:
            continue
        if rtt is None:
            timeouts += 1
        else:
            samples.append(rtt)

    stop.set()
    tester.shutdown()
    ecu.join(timeout=1.0)

    stats = summarize(samples)
    print(f"samples  {stats['count']}")
    print(f"timeouts {timeouts}")
    print(f"mean     {stats['mean_ms']:.3f} ms")
    print(f"p99      {stats['p99_ms']:.3f} ms")

    if stats["count"] != 100:
        print("FAIL: 有效样本应为 100", file=sys.stderr)
        return 1
    if timeouts != 0:
        print("FAIL: 不应有超时", file=sys.stderr)
        return 1
    if not 0 < stats["mean_ms"] < 50:
        print("FAIL: 均值超出合理范围", file=sys.stderr)
        return 1

    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
