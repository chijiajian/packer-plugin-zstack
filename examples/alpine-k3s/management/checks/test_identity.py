"""Host-side fixtures. No VM, system services or administrative access needed."""
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile
import unittest

CHECKS = Path(__file__).resolve().parent
BOOT = CHECKS.parent / "first-boot.sh"


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.marker = secrets.token_hex(20)
        self.put("etc/alpine-release", "test\n")

    def put(self, name, data, executable=False):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        if executable:
            path.chmod(0o755)
        return path


class ImageChecks(Fixture):
    def scan(self, result, marker=None):
        check = subprocess.run(
            ["sh", CHECKS / "identity.sh", self.root],
            input=self.marker if marker is None else marker,
            capture_output=True, text=True,
        )
        self.assertNotIn(self.marker, check.stdout + check.stderr)
        self.assertNotIn(str(self.root), check.stdout + check.stderr)
        self.assertEqual(check.returncode, result, check.stderr)

    def test_sealed_template(self):
        self.put("var/lib/rancher/k3s/agent/images/bundle.tar", "offline")
        self.put("etc/machine-id", "")
        self.scan(0)
        self.scan(2, marker="")
        self.scan(2, marker=self.marker + "\nextra")
        (self.root / "etc/alpine-release").unlink()
        self.scan(2)

    def test_runtime_files(self):
        for name in (
            "root/.ssh/authorized_keys", "home/packer/.ssh/authorized_keys2",
            "etc/ssh/ssh_host_ed25519_key", "etc/machine-id", "root/.kube/config",
            "tmp/cache.kubeconfig", "etc/rancher/k3s/k3s.yaml", "etc/rancher/node/password",
            "var/lib/rancher/k3s/agent/client-kubelet.key", "var/lib/zstack-management",
        ):
            with self.subTest(name=name):
                path = self.put(name, "fixture")
                self.scan(1)
                path.unlink()

    def test_cluster_state(self):
        for name in ("db/state.db", "token"):
            self.put("var/lib/rancher/k3s/server/" + name, "fixture")
            self.scan(1)

    def test_marker_crosses_read_boundary(self):
        data = "\x00" * (1024 * 1024 - 2) + self.marker
        path = self.put("etc/local.d/" + self.marker + ".start", data)
        self.scan(1)
        self.assertEqual(path.read_text(), data)

    def test_dangling_authorization(self):
        (self.root / "authorized_keys").symlink_to("missing")
        self.scan(1)


class GuestChecks(Fixture):
    # Substitute only the root, PATH and K3s executable in a temporary script.
    address = "192.0.2.10"

    def setUp(self):
        super().setUp()
        (self.root / "var/lib").mkdir(parents=True)
        self.put("etc/machine-id", "a" * 32)
        self.put("usr/local/bin/id", "#!/bin/sh\necho 0\n", True)
        self.put("usr/local/bin/ip", "#!/bin/sh\necho '2: eth0 inet 192.0.2.10/24 scope global eth0'\n", True)
        self.put("usr/local/bin/k3s", """#!/bin/sh
case $(umask) in 0022|022) ;; *) exit 9 ;; esac
test -z "${K3S_TOKEN:-}" && test -z "${K3S_URL:-}" || exit 8
printf '%s\\n' "$*" >> launches
""", True)
        self.log = self.put("launches", "")
        script = BOOT.read_text()
        for original, replacement in (
            ("\ncd /\n", '\ncd "$STAGING"\n'),
            ("PATH=/usr/local/sbin", "PATH=$STAGING/usr/local/bin:/usr/local/sbin"),
            ("HOME=/root /usr/local/bin/k3s", 'HOME=/root "$STAGING/usr/local/bin/k3s"'),
        ):
            self.assertEqual(script.count(original), 1)
            script = script.replace(original, replacement)
        self.probe = self.put("probe", script, True)

    def boot(self, expected, *args):
        before = self.log.read_text()
        check = subprocess.run(
            [self.probe, *args], cwd=self.root, capture_output=True, text=True,
            env={"STAGING": str(self.root), "K3S_TOKEN": self.marker, "K3S_URL": self.marker},
        )
        self.assertNotIn(self.marker, check.stdout + check.stderr)
        self.assertEqual(check.returncode == 0, expected, check.stderr)
        command = (
            "server --secrets-encryption --tls-san 192.0.2.10 --write-kubeconfig-mode 0600 "
            + "--node-name mgmt-" + "a" * 32 + " --node-ip 192.0.2.10 --flannel-iface eth0\n"
        )
        self.assertEqual(self.log.read_text(), before + (command if expected else ""))

    def test_refuse_unassigned_address_and_registration_input(self):
        self.boot(False)
        self.boot(False, "192.0.2.20")
        self.boot(False, self.marker)
        for label in ("expired", "wrong-target", "replay"):
            self.boot(False, self.address, label + self.marker)
        self.assertFalse((self.root / "var/lib/zstack-management").exists())

    def test_missing_identity(self):
        (self.root / "etc/machine-id").unlink()
        self.boot(False, self.address)
        self.assertFalse((self.root / "var/lib/zstack-management").exists())

    def test_cold_start_interruption_and_reboot(self):
        self.boot(True, self.address)
        self.boot(False, self.address)
        server = "var/lib/rancher/k3s/server/"
        token = self.put(server + "token", self.marker)
        self.put(server + "tls/server-ca.crt", "stub")
        db = self.put(server + "db/state.db", "invalid")
        self.boot(False, self.address)
        self.assertEqual(db.read_text(), "invalid")
        db.unlink()
        with sqlite3.connect(db) as conn:
            conn.execute("create table kine(value text)")
        self.boot(False, self.address)
        with sqlite3.connect(db) as conn:
            conn.execute("insert into kine values (?)", (self.marker,))
        snapshot = db.read_bytes()
        self.boot(True, self.address)
        self.boot(True, self.address)
        token.unlink()
        self.boot(False, self.address)
        (self.root / "var/lib/zstack-management").rmdir()
        self.boot(False, self.address)
        self.assertEqual(db.read_bytes(), snapshot)


if __name__ == "__main__":
    unittest.main()
