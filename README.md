# energy-storage-bms

[![ci](https://github.com/Dik-910/energy-storage-bms/actions/workflows/ci.yml/badge.svg)](https://github.com/Dik-910/energy-storage-bms/actions/workflows/ci.yml)

工商业储能电池簇监控系统。四个子仓库组成一条从电芯采样到上位机诊断的完整链路，
可在一台 Linux 主机上复现。

```
  can-studio                       上位机：诊断、DBC 监视、历史查询
      │  CAN 0x7E0/0x7E8   ·   MQTT gw/can
      ▼
  can-gateway                      Linux 用户态，epoll 单线程
      │  诊断逐帧转发  ·  周期帧旁路采集，500 ms 窗口聚合
      ▼
  ┌────────────┴────────────┐
can-node                  bms-node
车载 CAN 节点              储能电池从控
ISO-TP / UDS / Bootloader  AFE 采样 / SOC / SOH / 保护 / 接触器
```

`can-node` 与 `bms-node` 是两个独立的 ECU，处在同一层。后者复用前者的
CAN / ISO-TP / UDS 协议栈，用 `bms-node/tools/sync_stack.sh` 保持同步，
两者各自独立构建。

## 分层

| 层 | 仓库 | 平台 | 职责 |
|---|---|---|---|
| 上位机 | [can-studio](https://github.com/Dik-910/can-studio) | Python / PySide6 | 诊断编排、DBC 解析、SQLite 落库 |
| 网关 | [can-gateway](https://github.com/Dik-910/can-gateway) | Linux 用户态 | 路由、诊断会话映射、限速、MQTT 上行 |
| 节点 | [can-node](https://github.com/Dik-910/can-node) | STM32 裸机 | ISO-TP、UDS、A/B 双区 Bootloader |
| 从控 | [bms-node](https://github.com/Dik-910/bms-node) | STM32 裸机 | AFE 采样、SOC/SOH、四级保护、接触器 |

仓库之间的协议归属与接口依赖见
[can-gateway/docs/system.md](https://github.com/Dik-910/can-gateway/blob/main/docs/system.md)。

## 范围

包含：电芯电压电流温度采集、SOC/SOH 估算、四级保护与降额、被动均衡、
主接触器时序、UDS 诊断、A/B 双区刷写、CAN 路由、周期数据聚合上云、上位机监视与落库。

不包含：功率变换（PCS）控制、云端业务逻辑、电芯本体与热管理。

`mcu-gateway` 走 Modbus/RS485 接入现场仪表，与 CAN 链路无物理连接，属另一条产品线，
不计入本系统。

## 运行

```bash
make submodules        # 确认四个仓库都在同级目录
make demo              # 节点 -> 网关 -> MQTT -> 上位机落库
make measure           # 诊断往返延迟：直连 vs 经网关 vs 带负载
```

`make demo` 依赖两个虚拟 CAN 接口：

```bash
sudo modprobe vcan
sudo ip link add dev vcan0 type vcan
sudo ip link add dev vcan1 type vcan
sudo ip link set up vcan0 && sudo ip link set up vcan1
```

`vcan` 为运行时接口，重启后消失。

## 链路测量

`tools/measure_diag_latency.py` 测量 `3E 00`（TesterPresent）的往返时间。
请求与响应均为单帧，结果不含 ISO-TP 分段与流控开销。

三种接法：

| 标签 | 接法 | 用途 |
|---|---|---|
| `direct` | tester 在 vcan1 直连 ECU | 基线 |
| `gateway` | tester 在 vcan0，经网关转发 | 网关引入的开销 |
| `loaded` | 同上，另在 vcan0 灌 1000 帧/秒 | 无关流量下的转发延迟 |

2026-12-07 测量结果（vcan，每组 500 样本，零超时）：

| 接法 | p50 | p95 | p99 |
|---|---|---|---|
| `direct` | 0.078 ms | 0.127 ms | 0.142 ms |
| `gateway` | 0.125 ms | 0.175 ms | 0.204 ms |
| `loaded` | 0.125 ms | 0.194 ms | 0.278 ms |

延迟分解（p50）：工具与 vcan 回环 0.056 ms、节点处理 0.022 ms、网关转发 0.047 ms。
测量方法、优化前后的对照与适用边界见 [docs/metrics.md](docs/metrics.md)。

## 设计决策

| 决策 | 理由 | 代价 |
|---|---|---|
| 诊断逐帧转发，周期帧旁路采集 | 网关不复制整条总线，周期数据走聚合通道 | tester 侧收不到 `0x180`，需经 MQTT 获取 |
| 网关不解析 UDS 语义 | 服务与 DID 变更不需要改网关 | 请求内容不校验，责任留在节点侧 |
| 单线程 epoll，上行交独立线程 | 诊断延迟可预测；MQTT 阻塞不影响转发 | 单核跑满时诊断排队，靠两级限速兜底 |
| 从控复制协议栈，不做共享库 | 两个 ECU 的编译选项、Flash 布局与栈预算独立 | 协议栈两份副本，靠同步脚本保持一致 |
| 多帧请求只监督，不重传 | 重传会让接收方看到两个首帧，序号全乱 | 丢帧时只能等 tester 侧超时重发 |

## 代码规模

口径：`.c` + `.h`，排除 `test/` 与 `thirdparty/`，包含 `examples/`。

| 仓库 | 行数 | 断言 |
|---|---|---|
| can-node | 9.2k | 542 |
| can-gateway | 3.8k | 286 |
| bms-node | 13.7k | 532 |
| can-studio | 6.6k（Python） | 205 |
| 合计 | 33.3k | 1565 |
