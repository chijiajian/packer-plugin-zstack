"""Exercise private, disposable NoCloud guests. Never persist the ticket channel."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'base'))
from build import digest, overlay

HEX = '[0-9a-f]{64}'
REPORT = {'network': 'QEMU Unix stream only, static IPs, no uplink, no CNI',
          'scope': 'local KVM, not cloud CAPI', 'checks': []}


def record(stage):
    print(stage, flush=True)
    REPORT['checks'].append(stage)


def require(condition, stage):
    if not condition:
        raise RuntimeError(stage)


def media(name, role, number):
    folder = Path(name + '-seed')
    folder.mkdir()
    (folder / 'meta-data').write_text('instance-id: iid-' + name + '\nlocal-hostname: ' + name + '\n')
    (folder / 'network-config').write_text(f"""version: 2
ethernets:
  isolated:
    match:
      macaddress: "52:54:00:21:82:{number:02x}"
    set-name: isolated
    addresses: [10.82.0.{number}/24]
    routes:
      - to: default
        via: 10.82.0.254
    dhcp4: false
    dhcp6: false
    accept-ra: false
    optional: true
    ignore-carrier: true
""")
    observer = (HERE / 'observe.sh').read_text().replace('@ADDRESS@', f'10.82.0.{number}')
    (folder / 'vendor-data').write_text(observer)
    data = '' if not role else '#!/bin/sh\nset -eu\nprintf "%s\\n" ' + role + ' >/run/role\n'
    (folder / 'user-data').write_text(data)
    subprocess.run(['xorriso', '-as', 'mkisofs', '-quiet', '-V', 'CIDATA', '-J', '-R',
                    '-o', name + '.iso', str(folder)], check=True)


class Channel:
    def __init__(self, name, conn):
        self.name = name
        self.conn = conn
        self.buffer = b''

    def send(self, command):
        self.conn.sendall(command.encode() + b'\n')

    def expect(self, pattern, stage, timeout=360):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while b'\n' in self.buffer:
                line, self.buffer = self.buffer.split(b'\n', 1)
                message = line.strip().decode('ascii', errors='ignore')
                if message in ('observe', 'service', 'cloud', 'runtime', 'init-start'):
                    print(self.name, message, flush=True)
                if re.fullmatch('progress [a-z-]+ [a-z]+ [0-9]+', message):
                    print(self.name, message, flush=True)
                if message.startswith('diagnostic ') and message[11:] in (
                        'failed to validate nodeIP', 'failed to run Kubelet', 'failed to pull image',
                        'Failed to create pod sandbox', 'no default routes', 'failed to create container',
                        'failed to create shim task', 'not a valid node IP'):
                    print(self.name, message, flush=True)
                if re.fullmatch(pattern, message):
                    return message
                if re.fullmatch('failed [a-z-]+', message):
                    raise RuntimeError(self.name + ' ' + message)
            self.conn.settimeout(max(.1, deadline - time.monotonic()))
            try:
                data = self.conn.recv(4096)
            except TimeoutError:
                break
            require(data and len(self.buffer) < 4096, self.name + ' channel')
            self.buffer += data
        raise RuntimeError(self.name + ' timeout ' + stage)

    def identity(self):
        _, _, machine, ca, boot = self.expect(f'identity {self.name} {HEX} {HEX} {HEX}', 'identity').split()
        record(self.name + ' identity received')
        return dict(machine=machine, ca=ca, boot=boot)


def console(name, stream):
    for line in stream:
        for label in ('Cloud-init v', 'Failed to start', 'rehearse.service', 'WARNING', 'Traceback', 'Reached target Multi-User', 'ordering cycle'):
            if label.encode() in line:
                print(name, label, flush=True)


@contextmanager
def guest(source, name, role, number):
    record('starting ' + name)
    overlay(name, source)
    media(name, role, number)
    network = 'stream,id=link,addr.type=unix,addr.path=lan.sock,server=' + ('on' if name == 'cp' else 'off')
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(20)
        listener.bind(name + '.sock')
        listener.listen(1)
        proc = subprocess.Popen([
            'qemu-system-x86_64', '-machine', 'pc,accel=kvm', '-cpu', 'max', '-smp', '2',
            '-m', '2816' if name == 'cp' else '1792', '-nodefaults', '-display', 'none',
            '-uuid', str(uuid.uuid4()), '-smbios', 'type=1,product=offline-rehearsal',
            '-nic', 'none', '-netdev', network, '-device', f'virtio-net-pci,netdev=link,mac=52:54:00:21:82:{number:02x}',
            '-drive', 'file=' + name + ',if=virtio,format=qcow2', '-cdrom', name + '.iso',
            '-serial', 'stdio', '-serial', 'unix:' + name + '.sock'], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        threading.Thread(target=console, args=(name, proc.stdout), daemon=True).start()
        try:
            conn, _ = listener.accept()
            with conn, socket.socket(socket.AF_UNIX) as carrier:
                if name == 'cp':
                    for _ in range(50):
                        if Path('lan.sock').is_socket():
                            break
                        time.sleep(.1)
                    # Bring up the private link until the second VM is booted.
                    carrier.connect('lan.sock')
                channel = Channel(name, conn)
                channel.carrier = carrier
                channel.expect('online', 'cloud-init', 180)
                record(name + ' online')
                yield channel
                channel.send('poweroff')
                require(proc.wait(timeout=120) == 0, name + ' shutdown')
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def issue(cp, peer, short=False):
    cp.send('short' if short else 'ticket')
    peer.send(cp.expect(r'[a-z0-9]{6}\.[a-z0-9]{16} ' + HEX, 'issuance', 60))


def revoke(cp):
    cp.send('revoke')
    cp.expect('revoked', 'revocation', 60)


def members(cp, identities):
    for _ in range(30):
        cp.send('members')
        fresh = True
        for name, identity in identities.items():
            line = cp.expect(f'member {name} {HEX} {HEX} {HEX}', 'node list')
            _, _, machine, uid, boot = line.split()
            require(machine == identity['machine'], name + ' API machine mismatch')
            require(identity.setdefault('uid', uid) == uid, name + ' node replaced')
            fresh &= boot == identity['boot']
        if fresh:
            record('two registered nodes match current boots')
            return
        time.sleep(3)
    raise RuntimeError('stale API boot identity')


def rehearse(source):
    with guest(source, 'cp', 'init', 1) as cp:
        ids = {'cp': cp.identity()}
        cp.carrier.close()
        with guest(source, 'worker', 'join', 2) as worker:
            issue(cp, worker)
            ids['worker'] = worker.identity()
            revoke(cp)
            require(ids['cp']['ca'] == ids['worker']['ca'], 'different CA')
            require(ids['cp']['machine'] != ids['worker']['machine'], 'shared machine ID')
            members(cp, ids)
            REPORT['firstBoot'] = {name: values.copy() for name, values in ids.items()}
            record('rebooting both guests')
            for vm in cp, worker:
                vm.send('reboot')
            for vm in cp, worker:
                vm.expect('online', 'reboot', 150)
                now = vm.identity()
                original = ids[vm.name]
                require(all(original[k] == now[k] for k in ('machine', 'ca')) and original['boot'] != now['boot'],
                        vm.name + ' reboot identity mismatch')
                original.update(now)
            members(cp, ids)
            REPORT['secondBoot'] = ids
        for number, (name, role) in enumerate([('expired', 'expired'), ('interrupt', 'interrupt'),
                                                ('absent', ''), ('truncated', 'ini')], 3):
            with guest(source, name, role, number) as peer:
                if name in ('expired', 'interrupt'):
                    issue(cp, peer, short=name == 'expired')
                peer.expect(name, 'negative', 110)
                if name in ('expired', 'interrupt'):
                    revoke(cp)
                record('blocked ' + name)
        members(cp, ids)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path, help='runtime build output')
    parser.add_argument('report', type=Path, help='new JSON report outside the guest scratch area')
    args = parser.parse_args()
    root = args.directory.resolve()
    source = root / 'node-runtime.qcow2'
    metadata = json.loads((root / 'verification.json').read_text())
    inventory = root / 'inventory.json'
    require(not source.stat().st_mode & 0o222 and digest(source) == metadata['fileSha256'], 'candidate hash')
    require(digest(inventory) == metadata['inventorySha256'], 'inventory hash')
    for phase, check in [('install', 'installed'), ('cold', 'negatives'), ('audit', 'clean')]:
        require(check in metadata['phases'][phase]['checks'], 'unverified candidate')
    REPORT.update(fileSha256=metadata['fileSha256'], inventorySha256=metadata['inventorySha256'],
                  kubernetes=json.loads(inventory.read_text())['kubernetes'])
    original = Path.cwd()
    temp = None
    with args.report.open('x') as out:
        try:
            with tempfile.TemporaryDirectory(prefix='rehearsal-') as temp:
                os.chdir(temp)
                try:
                    rehearse(source)
                finally:
                    os.chdir(original)
            REPORT['passed'] = True
        except Exception as exc:
            REPORT['passed'] = False
            REPORT['failure'] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            print('Failure:', REPORT['failure'], flush=True)
        finally:
            REPORT['clean'] = temp is None or not Path(temp).exists()
            REPORT['unchanged'] = digest(source) == REPORT['fileSha256']
            REPORT['passed'] = REPORT.get('passed', False) and REPORT['clean'] and REPORT['unchanged']
            json.dump(REPORT, out, indent=2)
            out.write('\n')
    return 0 if REPORT['passed'] else 1


if __name__ == '__main__':
    def stop(*_):
        raise RuntimeError('interrupted')

    for sig in signal.SIGTERM, signal.SIGHUP, signal.SIGINT:
        signal.signal(sig, stop)
    sys.exit(main())
