#!/usr/bin/env python3
"""nof_aux_affinity — 把 nvmf_tgt 的所有非 reactor 线程钉到预留 aux 核。

为什么需要：aux 线程（spdk-diag-out、urma_bond_wrk、spdk_rpc 等）继承创建者
（第一个 reactor）的亲和，落在 reactor 的逻辑核上，与忙轮询 reactor 抢时间片
（实测 reactor_6 被内部抢占 1.2 万次、diag-out 被饿 36s）。SPDK 的 diag pin
helper 只覆盖 diag worker；外部 liburma 创建的 urma_bond_wrk 完全没覆盖。

本 watchdog 周期性枚举目标进程全部线程，把**非 reactor_*** 线程钉到 aux 核，
能抓住初始化后才创建的线程（如 URMA worker）。绝不触碰 reactor_* 线程。
自身也钉到 aux 核，不与 reactor 争核。目标进程退出后自动结束。
"""
import argparse
import os
import time
from pathlib import Path


def parse_cpus(text):
    cpus = set()
    for part in str(text).split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            lo, hi = part.split('-')
            cpus.update(range(int(lo), int(hi) + 1))
        else:
            cpus.add(int(part))
    return cpus


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--pid', required=True, type=int)
    ap.add_argument('--aux-cpus', required=True)
    ap.add_argument('--interval', type=float, default=2.0)
    args = ap.parse_args()
    aux = parse_cpus(args.aux_cpus)
    if not aux:
        return 0
    try:
        os.sched_setaffinity(0, aux)   # watchdog 自身也不占 reactor 核
    except OSError:
        pass
    task = Path('/proc', str(args.pid), 'task')
    while task.exists():
        try:
            tids = list(task.iterdir())
        except OSError:
            break
        for t in tids:
            try:
                comm = (t / 'comm').read_text().strip()
                if comm.startswith('reactor_'):
                    continue                      # reactor 留在自己的独占核
                tid = int(t.name)
                if not os.sched_getaffinity(tid) <= aux:
                    os.sched_setaffinity(tid, aux)  # 仅当逃出 aux 才重钉
            except (OSError, ValueError, ProcessLookupError):
                continue
        time.sleep(args.interval)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())