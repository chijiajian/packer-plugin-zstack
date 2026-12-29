"""Read-only checks for a mounted Ubuntu template. Never print file contents."""
import hashlib
import re
from pathlib import Path


def check(root, clean=True):
    if not (root / 'etc/os-release').is_symlink() and not (root / 'etc/os-release').is_file():
        return 'missing-system'
    for path in ('etc/kubernetes', 'var/lib/kubelet', 'var/lib/etcd', 'var/lib/rancher/k3s'):
        folder = root / path
        if folder.is_symlink() or (folder.exists() and any(folder.iterdir())):
            return 'cluster-state'
    if not clean:
        return None
    for name in ('etc/machine-id', 'var/lib/dbus/machine-id'):
        path = root / name
        if path.is_symlink() and name == 'var/lib/dbus/machine-id':
            if path.readlink().as_posix() == '/etc/machine-id':
                continue
        if path.is_symlink() or (path.exists() and path.read_bytes().strip() not in (b'', b'uninitialized')):
            return 'machine-id'
    if any((root / 'etc/ssh').glob('ssh_host_*')):
        return 'host-key'
    for home in [root / 'root', *(root / 'home').glob('*')]:
        for name in ('.ssh/authorized_keys', '.ssh/authorized_keys2', '.ssh/id_*'):
            for path in home.glob(name):
                if path.is_symlink() or path.stat().st_size:
                    return 'login-key'
        for name in ('.kube/config', '.aws/credentials', '.config/openstack/clouds.yaml',
                     '.zstack', '.docker/config.json'):
            if (home / name).exists() or (home / name).is_symlink():
                return 'credentials'
    if any((root / 'var/lib/cloud').glob('*')):
        return 'instance-cache'
    for directory in ('etc', 'var/log', 'root', 'home'):
        for path in (root / directory).rglob('*'):
            if path.is_symlink() or not path.is_file():
                continue
            with path.open('rb') as stream:
                tail = b''
                for block in iter(lambda: stream.read(65536), b''):
                    data = tail + block
                    if re.search(rb'CAPZ_TEST_CREDENTIAL|-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----', data):
                        return 'sensitive-content'
                    tail = data[-64:]
    return None


def identity(root, name):
    """Only hashes leave the guest. Fail closed on an incomplete boot."""
    machine = (root / 'etc/machine-id').read_bytes().strip()
    public = (root / 'etc/ssh/ssh_host_ed25519_key.pub').read_bytes().split()
    if not re.fullmatch(b'[0-9a-f]{32}', machine) or machine == b'0' * 32:
        raise ValueError('machine-id')
    if len(public) < 2 or public[0] != b'ssh-ed25519' or len(public[1]) < 32:
        raise ValueError('host-key')
    for path, expected in [('etc/hostname', 'node-demo-' + name),
                           ('var/lib/cloud/data/instance-id', 'iid-demo-' + name),
                           ('var/lib/node-demo-first-boot.log', 'first-boot')]:
        if (root / path).read_text().splitlines() != [expected]:
            raise ValueError(path)
    return [hashlib.sha256(v).hexdigest() for v in (machine, public[1])]
