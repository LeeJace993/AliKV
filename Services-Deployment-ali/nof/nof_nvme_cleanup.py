#!/usr/bin/env python3
"""Record this namespace incarnation's SSDs; release only those SSDs after stop."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid

PCI = Path('/sys/bus/pci/devices')
BLOCK = Path('/sys/block')
PROC = Path('/proc')
VFIO = Path('/dev/vfio')
UID = re.compile(r'[a-fA-F0-9-]{36}\Z')
BDF = re.compile(r'[a-fA-F0-9]{4}:[a-fA-F0-9]{2}:[a-fA-F0-9]{2}\.[0-7]\Z')
IDENTITY = ('class', 'vendor', 'device')


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.write-')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def driver(bdf):
    link = PCI / bdf / 'driver'
    return link.resolve(strict=True).name if link.exists() else None


def identity(bdf):
    return {key: (PCI / bdf / key).read_text().strip() for key in IDENTITY}


def validate(data, uid):
    if not UID.fullmatch(uid) or data.get('namespace_uid') != uid or data.get('version') != 1:
        raise ValueError('SSD record namespace UID/version mismatch')
    if not UID.fullmatch(data.get('pod_uid', '')) or type(data.get('released')) is not bool:
        raise ValueError('invalid SSD record owner/state')
    if not isinstance(data.get('devices'), list) or not data['devices']:
        raise ValueError('empty SSD record')
    if data.get('shared_allocation') and (
            type(data.get('store_slot')) is not int or data['store_slot'] not in (0, 1)
            or not Path(data.get('allocation_root', '')).is_absolute()):
        raise ValueError('invalid shared allocation metadata')
    for item in data['devices']:
        if (not BDF.fullmatch(item.get('bdf', '')) or item.get('original_driver') != 'nvme'
                or not str(item.get('class', '')).startswith('0x0108')
                or not all(key in item for key in IDENTITY)):
            raise ValueError('invalid SSD record device')


def record(root, uid, pod_uid, names, slot=0, shared=False, allowed=()):
    devices = []
    for name in names.split(','):
        if not re.fullmatch(r'nvme[0-9]+n[0-9]+', name):
            raise ValueError('invalid selected NVMe name: ' + name)
        matches = [p for p in (BLOCK / name).resolve(strict=True).parts if BDF.fullmatch(p)]
        if not matches or driver(matches[-1]) != 'nvme':
            raise ValueError('selected SSD is not bound to nvme: ' + name)
        bdf = matches[-1]
        if any(d['bdf'] == bdf for d in devices):
            raise ValueError('duplicate selected NVMe controller')
        devices.append(dict(identity(bdf), bdf=bdf, original_driver='nvme'))
    if sorted(d["bdf"] for d in devices) != sorted(allowed):
        raise ValueError("PCI list changed before takeover")
    data = dict(version=1, namespace_uid=uid, pod_uid=pod_uid, released=False, devices=devices)
    if shared:
        if slot not in (0, 1):
            raise ValueError('invalid Store slot')
        data.update(shared_allocation=True, allocation_root=str(Path(root)), store_slot=slot)
    validate(data, uid)
    # A new record per attempt preserves partial takeovers across container restarts.
    folder = Path(root) / '.nof-nvme' / uid
    folder.mkdir(parents=True, exist_ok=True)
    name = folder / (pod_uid + '-' + str(uuid.uuid4()) + '.json')
    atomic_json(name, data)
    return str(name)


def inspect_records(roots, uid):
    if not UID.fullmatch(uid):
        raise ValueError('invalid namespace UID')
    records = []
    for root in sorted(set(roots)):
        for path in sorted((Path(root) / '.nof-nvme' / uid).glob('*.json')):
            data = json.loads(path.read_text())
            validate(data, uid)
            if not data['released']:
                records.append(dict(path=str(path), data=data))
    return records


def check_unused(bdfs):
    """Check host processes, including targets left by a force-deleted Pod."""
    rdevs = set()
    for bdf in bdfs:
        dev = PCI / bdf
        nodes = []
        group = dev / 'iommu_group'
        if group.exists():
            gid = group.resolve(strict=True).name
            nodes += [VFIO / gid, VFIO / ('noiommu-' + gid)]
            # Group ownership is shared; do not detach a sibling controller.
            for mate in (group / 'devices').iterdir():
                if mate.name not in bdfs and driver(mate.name) == 'vfio-pci':
                    raise RuntimeError('VFIO group also contains unowned device: ' + mate.name)
        nodes += [VFIO / 'devices' / p.name for p in (dev / 'vfio-dev').glob('vfio*')]
        found = False
        for node in nodes:
            if node.exists() and stat.S_ISCHR(node.stat().st_mode):
                rdevs.add(node.stat().st_rdev)
                found = True
        if driver(bdf) == 'vfio-pci' and not found:
            raise RuntimeError('cannot identify VFIO device node for ' + bdf)
    for process in PROC.glob('[0-9]*'):
        try:
            fds = list((process / 'fd').iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
                # Device FDs obtained by ioctl may outlive the group FD.
                if 'vfio' in target and target.startswith('anon_inode:'):
                    raise RuntimeError('anonymous VFIO device FD still open: ' + str(fd))
                if target.startswith('/dev/vfio/'):
                    info = fd.stat()
                    if stat.S_ISCHR(info.st_mode) and info.st_rdev in rdevs:
                        raise RuntimeError('SSD still in use: ' + str(fd))
            except (FileNotFoundError, ProcessLookupError):
                continue


def write_control(path, value):
    Path(path).write_text(value)


def restore_records(records, uid):
    # Serialize release against selection and binding in both namespaces.
    # All targets use the same hostPath; legacy per-service ledgers still work.
    with contextlib.ExitStack() as stack:
        roots = sorted({entry['data']['allocation_root'] for entry in records
                        if entry['data'].get('shared_allocation')})
        default_root = Path('/var/lib/mooncake/nof-nvme-claims')
        if default_root.exists() and str(default_root) not in roots:
            roots.append(str(default_root))
        for root in sorted(set(roots)):
            for entry in records:
                if entry['data'].get('allocation_root') == root:
                    validate(entry['data'], uid)
                    if not Path(entry['path']).is_relative_to(Path(root) / '.nof-nvme' / uid):
                        raise ValueError('shared allocation ledger path mismatch')
            lock = stack.enter_context(open(Path(root) / 'allocation.lock', 'a+'))
            fcntl.flock(lock, fcntl.LOCK_EX)
            owned = set()
            for entry in records:
                current = json.loads(Path(entry['path']).read_text())
                validate(current, uid)
                if not current['released']:
                    owned.update(d['bdf'] for d in current['devices'])
            for path in (Path(root) / '.nof-nvme').glob('*/*.json'):
                data = json.loads(path.read_text())
                validate(data, path.parent.name)
                if data['released'] or data['namespace_uid'] == uid:
                    continue
                if owned & {d['bdf'] for d in data['devices']}:
                    raise ValueError('SSD is reserved by another namespace; refusing legacy release')
        return restore_records_locked(records, uid)


def restore_records_locked(records, uid):
    pending = []
    for entry in records:
        expected = entry['data']
        validate(expected, uid)
        current = json.loads(Path(entry['path']).read_text())
        validate(current, uid)
        # Retry must never reclaim a disk already released and reused elsewhere.
        comparable = dict(current, released=expected['released'])
        if comparable != expected:
            raise ValueError('SSD record changed: ' + entry['path'])
        if current['released']:
            continue
        for item in current['devices']:
            bdf = item['bdf']
            if identity(bdf) != {k: item[k] for k in IDENTITY}:
                raise ValueError('PCI identity changed: ' + bdf)
            if driver(bdf) not in ('nvme', 'vfio-pci', None):
                raise ValueError('unexpected driver: ' + bdf)
        pending.append((entry['path'], current))
    bdfs = {d['bdf'] for _, data in pending for d in data['devices']}
    if not bdfs:
        return []
    check_unused(bdfs)
    restored = []
    for path, data in pending:
        for item in data['devices']:
            bdf = item['bdf']
            if driver(bdf) != 'nvme':
                write_control(PCI / bdf / 'driver_override', '\n')
                if driver(bdf) == 'vfio-pci':
                    write_control(PCI.parent / 'drivers/vfio-pci/unbind', bdf + '\n')
                write_control(PCI.parent / 'drivers/nvme/bind', bdf + '\n')
            # Also clear an override left by a failure before unbind.
            write_control(PCI / bdf / 'driver_override', '\n')
            if driver(bdf) != 'nvme':
                raise RuntimeError('nvme driver did not bind: ' + bdf)
            restored.append(bdf)
        data['released'] = True
        atomic_json(path, data)
    return sorted(set(restored))



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("record", "release"))
    parser.add_argument("--disks")
    parser.add_argument("--shared-root", type=Path, required=True)
    parser.add_argument("--owner-uid", required=True)
    parser.add_argument("--bdfs", required=True)
    args = parser.parse_args()
    root, uid = args.shared_root, args.owner_uid
    allowed = sorted(args.bdfs.split(","))
    if not all(BDF.fullmatch(bdf) for bdf in allowed) or not UID.fullmatch(uid):
        parser.error("invalid PCI list or owner")
    if args.action == "record":
        if not args.disks or uid != os.environ["POD_UID"]:
            parser.error("missing disk names or invalid owner")
        print(record(root, uid, uid, args.disks, shared=True, allowed=allowed))
        return
    if not root.is_dir():
        parser.error("missing local claim root")
    records = inspect_records([root], uid)
    for entry in records:
        data = entry["data"]
        if (data["pod_uid"] != uid or not data.get("shared_allocation")
                or data["allocation_root"] != str(root) or data["store_slot"] != 0
                or sorted(d["bdf"] for d in data["devices"]) != allowed):
            parser.error("refusing to release unowned devices")
    print("restored PCI controllers", restore_records(records, uid))


if __name__ == "__main__":
    main()
