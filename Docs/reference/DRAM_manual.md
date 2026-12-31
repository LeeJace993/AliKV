# 场景二 DRAM 手工 Runbook（与 `ali_bench.py` 等价，兜底用）

> 来源：`wikis/测试流程.txt` 原步骤整理。每轮建议先 `python ali_bench.py all --tag <tag> --dry-run` 核对命令，
> 再实际执行；手工执行时按下面顺序逐条敲。

## 0. 前置确认（245 宿主机）

```bash
docker ps -a --format '{{.Names}}\t{{.Status}}' | grep codeagent
# 期望：codeagent-mooncake-master-1、codeagent-vllm-1、三节点 codeagent-mooncake-ssd-client-1 均 Up
# 上一轮日志已采集到 /home/p50065573/analysis_log/... 后再清理
ps -eo args | grep -E 'vllm serve|mooncake_master|mooncake_client' | grep -v grep
```

## 1. 启动监控（245）

```bash
docker start prometheus && docker start grafana
# Prometheus http://141.61.84.245:9090 → Targets 中 vllm、mooncake-master 均 up（绿色）
```

## 2. 清理日志（各节点各容器）

```bash
# 245: codeagent-mooncake-master-1 / codeagent-vllm-1；247/149/151: codeagent-mooncake-ssd-client-1
docker exec <container> bash -lc 'rm -rf /var/log/mooncake/* /mnt/ssd/*'
```

## 3. 启动 mooncake_master（245）

```bash
docker exec codeagent-mooncake-master-1 bash -lc \
  'cd /workspace/share && bash run_master_dram.sh > /var/log/mooncake/dram_master.log 2>&1 &'
docker exec codeagent-mooncake-master-1 bash -lc 'spdiag start'
docker exec codeagent-mooncake-master-1 bash -lc 'tail -f /var/log/mooncake/dram_master.log'
```

## 4. 启动 mooncake_client（247 / 149 / 151 三节点）

```bash
docker exec codeagent-mooncake-ssd-client-1 bash -lc \
  'cd /workspace/share && bash run_dram_client.sh > /var/log/mooncake/dram_client.log 2>&1 &'
docker exec codeagent-mooncake-ssd-client-1 bash -lc 'spdiag start'
```

## 5. 启动 vLLM

```bash
# Qwen3-8B（245）
docker exec codeagent-vllm-1 bash -lc 'cd /workspace/share && bash start_vllm_mooncake_ub_force.sh'
docker exec codeagent-vllm-1 bash -lc 'tail -f /workspace/share/vllm_8b.log'

# Qwen3.8-27B-FP8（247）
docker exec codeagent-vllm-qwen3.8-1 bash -lc 'cd /workspace/share && bash start_vllm_qwen3.8_mooncake_ub.sh'
docker exec codeagent-vllm-qwen3.8-1 bash -lc 'spdiag start'
```

## 6. 健康检查

```bash
docker exec codeagent-mooncake-master-1 bash -lc 'ss -ltn | grep -E "50055|18015|19005"'
docker exec codeagent-vllm-1 bash -lc 'curl -s -H "Authorization: Bearer local-token" http://127.0.0.1:8000/v1/models'
curl -s http://127.0.0.1:9090/api/v1/targets | python3 -m json.tool | grep -E '"job"|"health"'
```

## 7. 启动 Harbor（247）

```bash
cd /home/s30085340/codeagent
source ~/venvs/harbor/bin/activate
./run_terminal_batch.sh 89 32      # 任务数 89，并发 32（可调）
./run_swebench_batch.sh 128 128
harbor view jobs --host 141.61.84.247
```

## 8. 数据采集

```bash
# 各容器 spdiag show
docker exec <container> spdiag show

# mooncake 日志（245 与各 client 节点）
mkdir -p /home/yin/ali_analysis/<tag>/vllm && docker cp codeagent-vllm-1:/var/log/mooncake/. /home/yin/ali_analysis/<tag>/vllm/
mkdir -p /home/yin/ali_analysis/<tag>/master && docker cp codeagent-mooncake-master-1:/var/log/mooncake/. /home/yin/ali_analysis/<tag>/master/
mkdir -p /home/yin/ali_analysis/<tag>/client && docker cp codeagent-mooncake-ssd-client-1:/var/log/mooncake/. /home/yin/ali_analysis/<tag>/client/

# 分析（245 宿主机）
python3 /home/p50065573/analysis_log/scripts/mooncake_batch_analyze.py \
  -i /home/yin/ali_analysis/<tag>/vllm/ -o /home/yin/ali_analysis/<tag>/analyzed/

# Grafana CSV 导出（245 宿主机；Prometheus 仅保存 15 天）
cd /home/p50065573
rm -rf /home/yin/ali_analysis/<tag>/output
python3 grafana_export_v6_Benchmark.py \
  -from "<开始时间>" -to "<结束时间>" -o /home/yin/ali_analysis/<tag>/output
```

## 9. 清理

```bash
# 容器内杀进程（各容器执行）
pkill -f mooncake_client
pkill -f mooncake_master
pkill -f 'vllm serve'
# 清日志 / SSD
docker exec <container> bash -lc 'rm -rf /var/log/mooncake/* /mnt/ssd/*'
# 245 / 247 上删 Harbor 残留容器
docker ps -a --format '{{.Names}}' | grep '__env-main' | xargs -r docker rm -f
docker ps -a --format '{{.Names}}' | grep -c '__env-main'   # 应为 0
```
