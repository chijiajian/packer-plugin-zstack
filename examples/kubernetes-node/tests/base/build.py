"""Build and inspect one disposable QEMU candidate without SSH or network access."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
# https://cloud-images.ubuntu.com/releases/noble/release-20261213/SHA256SUMS
NOBLE = 'ce8aacfc51dca2628edf87901336f21d0443bb9961d8523e727f33d76c2c77e2'
DISKS = ['base', 'empty', 'a', 'b', 'reboot', 'dirty']


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def overlay(name, parent):
    subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2',
                    '-b', str(parent), name], check=True)


def stage(name, script, files):
    # Finish cloud-init before cleaning its working directory or inspecting disks.
    data = '#!/bin/sh\nset -eu\n'
    for target, path in [('stage.sh', script), *files]:
        encoded = base64.b64encode(path.read_bytes()).decode()
        data += f'echo {encoded} | base64 -d > /run/{target}\n'
    data += """cat > /run/finish.sh <<'END'
#!/bin/sh
if ! cloud-init status --wait >/dev/null; then
    echo cloud-init-failed >/dev/ttyS1
elif sh /run/stage.sh; then
    echo complete >/dev/ttyS1
else
    echo failed >/dev/ttyS1
fi
systemctl --no-block poweroff
END
systemd-run --no-block --unit=capz-stage --property=After=cloud-final.service /bin/sh /run/finish.sh
"""
    seed = Path(name + '-seed')
    seed.mkdir()
    (seed / 'meta-data').write_text(f'instance-id: iid-capz-{name}\nlocal-hostname: capz-{name}\n')
    (seed / 'user-data').write_text(data)
    return seed


def make_iso(name, seed):
    folder = Path(name + '-cidata')
    shutil.copytree(seed, folder)
    # No DHCP, default route or host forwarding.
    (folder / 'network-config').write_text(
        'version: 2\nethernets:\n  isolated:\n    match:\n      driver: virtio_net\n'
        '    dhcp4: false\n    dhcp6: false\n    optional: true\n')
    subprocess.run(['xorriso', '-as', 'mkisofs', '-quiet', '-V', 'CIDATA', '-J', '-R',
                    '-o', name + '.iso', str(folder)], check=True)


def monitor(command, **arguments):
    with socket.socket(socket.AF_UNIX) as control:
        control.settimeout(15)
        control.connect('monitor.sock')
        with control.makefile('rb') as reader:
            if 'QMP' not in json.loads(reader.readline()):
                raise RuntimeError('missing QMP greeting')
            for request in [{'execute': 'qmp_capabilities'},
                            {'execute': command, 'arguments': arguments}]:
                control.sendall(json.dumps(request).encode() + b'\n')
                while True:
                    reply = json.loads(reader.readline())
                    if 'error' in reply:
                        raise RuntimeError(reply['error']['desc'])
                    if 'return' in reply:
                        break
            return reply['return']


def boot(name, seed, inspect=False):
    start = time.monotonic()
    print('Booting', name, flush=True)
    instance = 'a' if name == 'reboot' else name
    number = ['builder', 'inspector', 'empty', 'a', 'b'].index(instance) + 1
    make_iso(name, seed)
    status = Path(name + '.status')
    console = Path(name + '.console')
    accel = 'kvm:tcg' if os.access('/dev/kvm', os.R_OK | os.W_OK) else 'tcg'
    args = ['qemu-system-x86_64', '-machine', 'pc,accel=' + accel, '-cpu', 'max', '-smp', '2',
            '-m', '1024', '-nodefaults', '-vga', 'std',
            '-uuid', str(uuid.UUID(int=number)), '-smbios', 'type=1,product=capz-' + instance,
            '-display', 'none', '-no-reboot', '-nic', 'none',
            '-device', f'virtio-net-pci,mac=52:54:00:12:34:0{number}',
            '-drive', f'file={name},if=virtio,format=qcow2', '-cdrom', name + '.iso',
            '-qmp', 'unix:monitor.sock,server=on,wait=off',
            '-serial', 'file:' + str(console), '-serial', 'file:' + str(status)]
    if inspect:
        for disk in DISKS:
            ro = 'off' if disk == 'dirty' else 'on'
            args += ['-drive', f'if=none,id=check-{disk},file={disk},format=qcow2,readonly={ro}']
    proc = subprocess.Popen(args)
    deadline = time.monotonic() + 1200
    triggered = False
    hypervisor = None
    try:
        while proc.poll() is None:
            if hypervisor is None and Path('monitor.sock').is_socket():
                hypervisor = 'kvm' if monitor('query-kvm')['enabled'] else 'tcg'
                print(f'{name} accelerator: {hypervisor}', flush=True)
            if time.monotonic() > deadline:
                raise TimeoutError(name)
            if not triggered and inspect and status.exists() and b'attach' in status.read_bytes():
                for disk in DISKS:
                    monitor('device_add', driver='virtio-blk-pci', drive='check-' + disk, serial=disk)
                triggered = True
            if not triggered and name in ('a', 'b', 'reboot', 'empty') and console.exists():
                if re.search(rb'Cloud-init v.*finished at', console.read_bytes()):
                    monitor('system_powerdown')
                    triggered = True
            time.sleep(1)
        if proc.returncode:
            raise RuntimeError('QEMU failed: ' + name)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        console.unlink(missing_ok=True)
    print(f'{name} shutdown after {time.monotonic() - start:.1f}s', flush=True)
    if name in ('builder', 'inspector'):
        lines = status.read_text().splitlines()
        if not lines or lines[-1] != 'complete':
            errors = [v for v in lines if re.fullmatch(
                'rejected [a-z]+ [a-z-]+|cloud-init-failed|hardware|datasource|drivers|timesync|cleanup', v)]
            raise RuntimeError('guest failed: ' + name + ' ' + ', '.join(errors))
        return lines, hypervisor
    if not triggered:
        raise RuntimeError('cloud-init did not complete: ' + name)
    return [], hypervisor


def verify(lines):
    if lines[:3] != ['attach', 'base ok', 'empty ok'] or lines[6:] != ['dirty ok', 'complete']:
        raise ValueError('missing disk or pollution evidence')
    values = {}
    for item, line in zip(('a', 'b', 'reboot'), lines[3:6]):
        if not re.fullmatch(item + r' [a-f0-9]{64} [a-f0-9]{64}', line):
            raise ValueError('invalid identity report: ' + item)
        values[item] = line.split()[1:]
    if values['a'] != values['reboot'] or any(a == b for a, b in zip(values['a'], values['b'])):
        raise ValueError('clone identity collision or restart drift')


def build(source, out):
    if digest(source) != NOBLE:
        raise ValueError('expected the signed Ubuntu Noble release-20261213 amd64 digest')
    subprocess.run(['sh', str(HERE / 'nocloud/check.sh')], check=True)
    out.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=out) as work:
        os.chdir(work)
        overlay('builder', source)
        seed = stage('builder', ROOT / 'prepare-base.sh', [('capz-sanitize.sh', ROOT / 'sanitize.sh')])
        checks, builder_accel = boot('builder', seed)
        if checks != ['hardware', 'datasource', 'drivers', 'timesync', 'cleanup', 'complete']:
            raise ValueError('incomplete builder checks')
        accelerators = {'builder': builder_accel}
        subprocess.run(['qemu-img', 'convert', '-c', '-f', 'qcow2', '-O', 'qcow2',
                        'builder', 'base'], check=True)
        base = Path('base')
        base.chmod(0o400)
        before = digest(base)
        empty = Path('blank')
        empty.mkdir()
        (empty / 'meta-data').write_text('instance-id: iid-empty\n')
        (empty / 'user-data').touch()
        for name in ('empty', 'a', 'b', 'reboot'):
            overlay(name, 'a' if name == 'reboot' else 'base')
            seed = empty if name == 'empty' else HERE / 'nocloud' / ('a' if name == 'reboot' else name)
            _, accelerators[name] = boot(name, seed)
        overlay('dirty', 'base')
        overlay('inspector', source)
        seed = stage('inspector', HERE / 'inspect.sh', [('audit.py', HERE / 'audit.py')])
        result, accelerators['inspector'] = boot('inspector', seed, inspect=True)
        verify(result)
        if digest(base) != before:
            raise RuntimeError('read-only base changed')
        if None in accelerators.values():
            raise ValueError('missing accelerator evidence')
        report = ['source-sha256 ' + NOBLE, 'accelerators ' + json.dumps(accelerators),
                  'builder ' + ' '.join(checks), *result, 'sha256 ' + before]
        (out / 'verification.txt').write_text('\n'.join(report) + '\n')
        base.rename(out / 'node-base.qcow2')
        os.chdir(out)
        print('Verified node-base.qcow2 sha256:', before)


if __name__ == '__main__':
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
