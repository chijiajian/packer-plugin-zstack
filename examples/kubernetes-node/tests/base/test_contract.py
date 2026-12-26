"""Synthetic disk trees and serial reports only. No VM or cloud access."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from audit import check, identity
from build import verify


class CandidateChecks(unittest.TestCase):
    def create_disk(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.write('etc/os-release', 'ID=ubuntu')
        self.write('etc/machine-id', 'uninitialized\n')

    def write(self, path, contents):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents)
        return file

    def test_contamination(self):
        cases = {
            'root/.ssh/authorized_keys': 'login-key',
            'home/ubuntu/.ssh/authorized_keys': 'login-key',
            'etc/ssh/ssh_host_ed25519_key': 'host-key',
            'root/.aws/credentials': 'credentials',
            'root/.kube/config': 'credentials',
            'etc/machine-id': 'machine-id',
            'var/lib/cloud/instances/demo/user-data.txt': 'instance-cache',
            'etc/kubernetes/pki/ca.key': 'cluster-state',
            'var/lib/etcd/member/data': 'cluster-state',
            'var/lib/kubelet/config.yaml': 'cluster-state',
            'var/lib/rancher/k3s/server/db/state.db': 'cluster-state',
            'var/log/cloud-init-output.log': 'sensitive-content',
            'etc/environment': 'sensitive-content',
        }
        for path, category in cases.items():
            with self.subTest(path=path):
                self.create_disk()
                self.assertIsNone(check(self.root))
                self.write(path, 'x' * 65530 + 'CAPZ_TEST_CREDENTIAL')
                self.assertEqual(check(self.root), category)

    def test_boot_marker(self):
        self.create_disk()
        self.write('etc/machine-id', '1' * 32)
        self.write('etc/hostname', 'node-demo-a')
        self.write('etc/ssh/ssh_host_ed25519_key.pub', 'ssh-ed25519 ' + 'X' * 48)
        self.write('var/lib/cloud/data/instance-id', 'iid-demo-a')
        marker = self.write('var/lib/node-demo-first-boot.log', 'first-boot\n')
        self.assertEqual(len(identity(self.root, 'a')), 2)
        marker.write_text('first-boot\nfirst-boot\n')
        with self.assertRaises(ValueError):
            identity(self.root, 'a')

    def test_incomplete_or_duplicate_evidence(self):
        a, b = '1' * 64 + ' ' + '2' * 64, '3' * 64 + ' ' + '4' * 64
        lines = ['attach', 'base ok', 'empty ok', 'a ' + a, 'b ' + b, 'reboot ' + a,
                 'dirty ok', 'complete']
        verify(lines)
        for i, invalid in [(4, 'b ' + a), (5, 'reboot ' + b), (6, 'dirty missing')]:
            with self.assertRaises(ValueError):
                verify(lines[:i] + [invalid] + lines[i + 1:])

    def test_shell_syntax(self):
        for name in ('prepare-base.sh', 'sanitize.sh', 'tests/base/inspect.sh'):
            script = Path(__file__).resolve().parents[2] / name
            subprocess.run(['sh', '-n', str(script)], check=True)


if __name__ == '__main__':
    unittest.main()
