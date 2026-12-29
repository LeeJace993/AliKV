#!/usr/bin/env python3
"""Read-only hugetlbfs validation, shared by the host and the Target container."""
import os
import re
import sys
from pathlib import Path

PAGE_BYTES = 2 * 1024 * 1024


def mounts():
    result = {}
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ", 1)
        fields = left.split()
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        result.setdefault(path, []).append(right.split()[0])
    return result


def choose(candidates, table):
    errors = []
    for candidate in candidates:
        path = str(Path(candidate).resolve())
        types = table.get(path, [])
        # Binding /dev recursively and then /dev/hugepages can stack two
        # hugetlbfs entries. statvfs below measures the visible mount.
        if set(types) != {"hugetlbfs"}:
            errors.append(f"{path} 文件系统 {','.join(types) or '无独立挂载'}")
            continue
        try:
            stat = os.statvfs(path)
        except OSError as exc:
            errors.append(f"{path} {exc}")
            continue
        # hugetlbfs reports the mount's page size even when pagesize= is omitted.
        if stat.f_bsize != PAGE_BYTES:
            errors.append(f"{path} hugetlbfs 实际页大小 {stat.f_bsize} B")
        elif stat.f_flag & os.ST_RDONLY:
            errors.append(f"{path} hugetlbfs 只读")
        else:
            return path
    available = ", ".join(p for p, types in table.items() if "hugetlbfs" in types)
    raise ValueError("需要可写的 2 MiB hugetlbfs。" + "，".join(errors) +
                     f"。当前 hugetlbfs 挂载点 {available or '无'}")


if __name__ == "__main__":
    try:
        print(choose(sys.argv[1:], mounts()))
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
