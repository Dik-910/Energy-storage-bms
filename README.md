# battery-monitoring-system

工商业储能电池簇监控系统。**本仓库是系统入口，不含产品代码**——四个子仓库组成一条
从电芯采样到上位机诊断的完整链路，全部可在一台 Linux 机器上复现，不需要电池、
不需要 CAN 硬件。

> `bms-node` 是这条链路上的**从控节点**，一个 ECU，与 `can-node` 并列同层。
> 本仓库是它们的上层入口，两者不是同一层的东西。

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

## 系统边界

输入是电芯的电压、电流、温度，以及总线上两类 CAN 帧：tester 发往 `0x7E0` 的诊断请求、
节点周期发出的 `0x180` / `0x181`。输出是 CAN 上的诊断响应和 MQTT 主题 `gw/can` 上的
聚合 JSON。

链路之外的部分不做：功率变换（PCS）的控制、云端业务逻辑、电芯本体与热管理。
`mcu-gateway` 走 Modbus/RS485 接入现场仪表，与这条 CAN 链路没有物理连接，属于并行的
另一条产品线，**不在本系统内**。

## 分层

| 层 | 仓库 | 平台 | 职责 |
|---|---|---|---|
| 上位机 | [can-studio](https://github.com/Dik-910/can-studio) | Python / PySide6 | 诊断编排、DBC 解析、SQLite 落库 |
| 网关 | [can-gateway](https://github.com/Dik-910/can-gateway) | Linux 用户态 | 路由、诊断会话映射、限速、MQTT 上行 |
| 节点 | [can-node](https://github.com/Dik-910/can-node) | STM32 裸机 | ISO-TP、UDS、A/B 双区 Bootloader |
| 从控 | [bms-node](https://github.com/Dik-910/bms-node) | STM32 裸机 | AFE 采样、SOC/SOH、四级保护、接触器 |

`can-node` 与 `bms-node` 同层并列，是两个独立的 ECU。后者复用前者的 CAN/ISO-TP/UDS
协议栈，用 `bms-node/tools/sync_stack.sh` 保持同步，两者各自独立构建。

仓库之间的协议归属、接口依赖与单仓库无法覆盖的联调项，见
[can-gateway/docs/system.md](https://github.com/Dik-910/can-gateway/blob/main/docs/system.md)。

## 快速开始

```bash
make submodules        # 确认四个仓库都在同级目录
make demo              # 节点 -> 网关 -> MQTT -> 上位机落库
make measure           # 诊断往返延迟：直连 vs 经网关 vs 带负载
```

`make demo` 依赖 `vcan0` / `vcan1` 两个虚拟 CAN 接口。创建方式：

```bash
sudo modprobe vcan
sudo ip link add dev vcan0 type vcan
sudo ip link add dev vcan1 type vcan
sudo ip link set up vcan0 && sudo ip link set up vcan1
```

`vcan` 是运行时接口，重启后消失，需要重新创建。

## 链路测量

`tools/measure_diag_latency.py` 对 `3E 00`（TesterPresent）测量往返时间。请求与响应
都是单帧，结果不含 ISO-TP 分段与流控的开销，反映的是转发路径本身。

同一份脚本跑三种接法：

| 标签 | 接法 | 用途 |
|---|---|---|
| `direct` | tester 在 vcan1 直连 ECU | 基线 |
| `gateway` | tester 在 vcan0，经网关转发 | 网关引入的开销 |
| `loaded` | 同上，另在 vcan0 灌 1000 fps | 无关流量下的转发延迟 |

后两者与基线之差就是网关的转发成本。`make measure` 一次跑完三种接法，
结果追加写入 `metrics.jsonl`，人读格式直接打印。

2026-12-07 的测量结果（vcan，每组 500 样本，零超时）：

| 接法 | p50 | p95 | p99 |
|---|---|---|---|
| `direct` | 0.078 ms | 0.127 ms | 0.142 ms |
| `gateway` | 0.125 ms | 0.175 ms | 0.204 ms |
| `loaded`（1000 帧/秒） | 0.125 ms | 0.194 ms | 0.278 ms |

节点主循环由固定睡眠改为等待可读后，端到端 p50 从 1.107 ms 降到 0.125 ms。
延迟分解（工具回环 0.056 / 节点处理 0.022 / 网关转发 0.047）、优化内容与
测量边界见 [docs/metrics.md](docs/metrics.md)。

## 设计取舍

**诊断逐帧转发，周期帧不转发。** 真实网关不会把整条总线的数据复制到另一条总线上；
周期帧留在节点所在的接口上，由网关旁路采集后聚合上云。因此站在 `can-studio` 后面
看不到 `0x180` 不是丢帧。

**网关不解析 UDS 语义。** 只按会话映射改写 ID 并监督响应超时，服务与 DID 的变更
不需要改网关。代价是网关无法对请求内容做校验，这层责任留在节点侧。

**单线程 epoll 而非线程池。** 诊断延迟需要可预测：线程池里一个诊断报文可能排在
几十个周期报文后面。上行 MQTT 交给独立线程，用有界环形队列交接，生产者只入队不阻塞。

**从控复制协议栈而非链接成库。** 两个 ECU 的编译单元、Flash 布局与栈预算各不相同，
共享静态库会把两者绑在同一套编译选项上。代价是协议栈有两份副本，用同步脚本保证一致。

## 代码规模

| 仓库 | 行数（不含测试与第三方） | 断言 |
|---|---|---|
| can-node | 15.0k | 542 |
| can-gateway | 7.0k | 286 |
| bms-node | 16.6k | 487 |
| can-studio | 6.6k | 205 |
