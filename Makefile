# 顶层仓库：把四个子仓库串成一条链路，并测量这条链路。

PY := /usr/bin/python3
REPOS := can-node can-gateway bms-node can-studio

# 子仓库共用的 Python 依赖目录，不在本仓库内
export PYTHONPATH := $(abspath ../.pylibs)

.PHONY: help submodules demo live measure check clean

help:
	@echo "make submodules  确认四个子仓库就位"
	@echo "make demo        全链路演示：节点 -> 网关 -> MQTT -> 上位机"
	@echo "make live        起长跑链路（节点 + 网关），供界面或 candump 观察"
	@echo "make measure     测量诊断往返延迟，对比直连与经网关（需要 vcan0/vcan1）"
	@echo "make check       不依赖 CAN 接口的自检"

submodules:
	@missing=0; \
	for r in $(REPOS); do \
	    if [ -d ../$$r ]; then echo "  ok   $$r"; \
	    else echo "  缺   $$r"; missing=1; fi; \
	done; \
	exit $$missing

demo: submodules
	$(MAKE) -C ../can-gateway demo

live: submodules
	bash tools/run_live.sh

measure: submodules
	bash tools/run_stack.sh

check: submodules
	@$(PY) tools/measure_diag_latency.py --help >/dev/null && echo "  ok   measure_diag_latency.py"
	@bash -n tools/run_stack.sh && echo "  ok   run_stack.sh"
	@bash -n tools/run_live.sh && echo "  ok   run_live.sh"

clean:
	@$(PY) -c "import os; [os.remove(p) for p in ('metrics.jsonl',) if os.path.exists(p)]"
