1. docker&images
245:

docker:
vllm: codeagent-vllm
mooncake_master: codeagent-mooncake-master-1
mooncake_store: codeagent-mooncake-ssd-client

images:
vllm: codeagent-vllm
mooncake_master: codeagent-mooncake-master
mooncake_store: codeagent-mooncake-ssd-client
2. 测试示例
2.1 启动vllm&mooncake
#DRAM
# mooncake_master: 245
docker exec -it codeagent-mooncake-master-1 bash

cd /workspace/share
bash run_master_dram.sh > /var/log/mooncake/dram_master.log 2>&1 &
tail -f /var/log/mooncake/dram_master.log       #日志

# mooncake_client: 三节点
docker exec -it codeagent-mooncake-ssd-client bash

cd /workspace/share
bash run_dram_client.sh > /var/log/mooncake/dram_client.log 2>&1 & ## 每个节点提供的内存为128GB

# vllm: 
Qwen3-8B: 245
docker exec -it codeagent-vllm bash

cd /workspace/share
bash start_vllm_mooncake_ub_force.sh
tail -f vllm_8b.log       #日志
2.2 启动轨迹回放器
245:
cd /home/y00909761/KVCacheBenchmark

source .venv/bin/activate

bash swe_replay.sh 8
3. 实际测试
1. 启动自己的mooncake容器 (内存场景mooncake_store Mem Storage >= 144GB): 
docker run -d \
  --gpus all \
  --runtime=nvidia \
  --name codeagent-mooncake-ssd-client-1 \
  --net=host \
  --pid=host \
  --privileged \
  --restart=always \
  -w /workspace \
  -v /dev:/dev \
  -v /usr/local/cuda-12.9:/usr/local/cuda \
  -v /mnt/ssd:/mnt/ssd \
  -v /mnt/hugepages:/mnt/hugepages \
  -v /home/w50061600/share:/workspace/share \
  codeagent-mooncake-ssd-client:latest \
  tail -f /dev/null

2. 更换mooncake_master, mooncake_store里mooncake版本，vllm的是否需要更改暂不确定，如果不改跑不通则也需要更新。

3. 更新完mooncake后打包成自己的镜像分发到四节点

4. 2节点测试：mooncake_master, mooncake_store在149启动，使用裸设备，bond_mode=standalone, bond_level=port, 要求只能用到50GB/s的urma带宽，进行测试；
   4节点测试：在149启动mooncake_master, 在四节点启动mooncake_store, 使用bonding设备，bond_mode=balance, bond_level=iodie, 开启vsegment，进行测试。
