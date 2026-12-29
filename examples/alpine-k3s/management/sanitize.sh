#!/bin/sh
# Internal, network-disabled Docker assembly step. All writes stay inside the
# disposable container created by prepare.py, never a live management root.
set -eu
[ "$0" = /build/sanitize.sh ] && [ -f /.dockerenv ] && [ ! -e /target ] || exit 2
export LC_ALL=C
cd /offline
# Recheck after transfer, then let apk enforce the upstream signing keys.
awk 'length($1)==64 {n=split($3,p,"/"); print $1 "  " ($2=="k3s" ? "" : $2 "/") p[n]}' /build/base.lock |
    sha256sum -cs -
apk add --quiet --no-network --repositories-file /dev/null /offline/tools/*.apk
mkdir -p /target/etc/apk
cp -r /etc/apk/keys /target/etc/apk
apk add --quiet --no-network --repositories-file /dev/null --root /target --initdb /offline/guest/*.apk
cd /target
test -s boot/initramfs-virt
test -s boot/vmlinuz-virt
mkdir -p usr/local/bin usr/local/sbin var/lib/rancher/k3s/agent/images
install -m 0755 /offline/k3s usr/local/bin/k3s
install -m 0755 /build/first-boot.sh usr/local/sbin/management-start
install -m 0755 /build/checks/management-api.sh usr/local/sbin/management-api
cp /offline/k3s-airgap-images-amd64.tar.gz var/lib/rancher/k3s/agent/images/

# BIOS disk with a single DHCP-enabled management NIC.
cat >etc/network/interfaces <<'NETWORK'
auto lo
iface lo inet loopback

auto eth0
iface eth0 inet dhcp
NETWORK
printf '%s\n' 'LABEL=MGMTROOT / ext4 defaults 0 1' >etc/fstab
printf '%s\n' 'net.ipv4.ip_forward=1' >etc/sysctl.conf
printf '%s\n' overlay br_netfilter >etc/modules
cat >etc/init.d/management <<'SERVICE'
#!/sbin/openrc-run
supervisor=supervise-daemon
command=/usr/local/sbin/management-start
respawn_delay=10
respawn_max=3
output_log=/var/log/management.log
error_log=/var/log/management.log

depend() {
    need networking cgroups localmount machine-id
    after modules sysctl
}

start_pre() {
    local address
    address=$(ip -o -4 addr show dev eth0 scope global | awk '
        $3 == "inet" { split($4,a,"/"); ip=a[1]; n++ }
        END { if(n!=1) exit 1; print ip }
    ') || { eerror "Expected one IPv4 address on eth0"; return 1; }
    command_args="$address"
    umask 077
    touch /var/log/management.log
    chmod 0600 /var/log/management.log
}
SERVICE
chmod 0755 etc/init.d/management
# An independent OpenRC service waits for K3s without blocking console login.
(cd /bundle && sha256sum -cs /build/bundle.sha256 && sha256sum -cs SHA256SUMS)
mkdir -p opt
mv /bundle opt/capz
install -m 0755 /build/install.sh usr/local/sbin/capz-install
install -m 0644 /build/readiness.sh usr/local/sbin/capz-readiness
install -m 0644 /build/plan etc/capz-plan
cp /build/bundle.sha256 etc/capz.sha256
cp -r /build/stages etc/capz-stages
# A clock older than the build by over one day needs operator intervention.
echo $(( $(date -u +%s) - 86400 )) >etc/capz-epoch
cat >etc/capz-probe.yaml <<'PROBE'
apiVersion: cert-manager.io/v1
kind: Issuer
metadata:
  namespace: cert-manager
  name: capz-probe
spec:
  selfSigned: {}
---
apiVersion: cert-manager.io/v1
kind: Certificate
metadata:
  namespace: cert-manager
  name: capz-probe
spec:
  secretName: capz-probe
  dnsNames: [capz-probe.cert-manager.svc]
  issuerRef:
    name: capz-probe
    kind: Issuer
PROBE
(cd /target && sha256sum etc/capz-plan etc/capz-probe.yaml etc/capz-epoch etc/capz-stages/*.yaml |
    sed 's|  etc/|  /etc/|' >etc/capz-plan.sha256)
cat >etc/init.d/capz <<'SERVICE'
#!/sbin/openrc-run
command=/usr/local/sbin/capz-install
command_background=yes
pidfile=/run/capz-install.pid
output_log=/var/log/capz.log
error_log=/var/log/capz.log
depend() {
    need management
}
start_pre() {
    umask 077
    touch /var/log/capz.log
    chmod 0600 /var/log/capz.log
}
SERVICE
chmod 0755 etc/init.d/capz

# The protected VM console is the only place to set a per-instance password.
# No network login service and no automatic platform registration.
sed -i 's/^root:[^:]*:/root:!:/' etc/shadow
cat >usr/local/sbin/management-login <<'CONSOLE'
#!/bin/sh
set -eu
if grep -q '^root:!:' /etc/shadow; then
    printf '%s\n' 'Set an instance-specific administrator password on the protected console.'
    /usr/bin/passwd root
fi
exec /bin/login
CONSOLE
chmod 0755 usr/local/sbin/management-login
sed -i 's|^tty1::.*|tty1::respawn:/sbin/getty -n -l /usr/local/sbin/management-login 38400 tty1|' etc/inittab
chroot /target /bin/sh -ec 'test -x /usr/bin/passwd; test -x /bin/login; test -x /sbin/getty'
enable() {
    level=$1
    shift
    mkdir -p "etc/runlevels/$level"
    for service; do
        test -x "etc/init.d/$service"
        ln -sf "/etc/init.d/$service" "etc/runlevels/$level/$service"
    done
}
enable sysinit devfs dmesg mdev hwdrivers
enable boot modules hwclock sysctl hostname bootmisc machine-id cgroups networking
enable default management capz
enable shutdown killprocs savecache mount-ro

# No construction VM or builder login is used. Remove installation artifacts,
# then reject unexpected credentials instead of blindly deleting any live data.
marker=$(head -c 32 /dev/urandom | sha256sum | cut -d' ' -f1)
mkdir -p root/.ssh
printf '%s\n' "$marker" >root/.ssh/authorized_keys
rm -f etc/machine-id var/lib/dbus/machine-id var/log/apk.log etc/ssh/ssh_host_* root/.ssh/authorized_keys*
printf '%s\n' "$marker" | sh /build/checks/identity.sh /target

# Create a FAT boot partition and populate ext4 directly, without mounting
# either one. The data partition occupies the remainder of a sparse 12 GiB disk.
cd /
truncate -s 96M /bootvol
mkfs.fat -F 32 -h 2048 /bootvol
syslinux --install /bootvol
cat >/syslinux.cfg <<'BOOT'
DEFAULT management
PROMPT 0
TIMEOUT 1
SERIAL 0 115200
LABEL management
  LINUX /vmlinuz
  INITRD /initrd
  APPEND root=LABEL=MGMTROOT rootfstype=ext4 modules=virtio_pci,virtio_blk,virtio_net,ext4 rw console=tty0 console=ttyS0,115200n8
BOOT
mcopy -i /bootvol /target/boot/vmlinuz-virt ::vmlinuz
mcopy -i /bootvol /target/boot/initramfs-virt ::initrd
mcopy -i /bootvol /syslinux.cfg ::syslinux.cfg
truncate -s 12G /management.raw
sfdisk --quiet /management.raw <<'TABLE'
label: dos
start=2048, size=196608, type=c, bootable
start=198656, type=83
TABLE
dd if=/usr/share/syslinux/mbr.bin of=/management.raw bs=440 count=1 conv=notrunc
dd if=/bootvol of=/management.raw bs=1M seek=1 conv=notrunc
mke2fs -q -F -t ext4 -b 4096 -L MGMTROOT -d /target -E offset=101711872,lazy_itable_init=1,lazy_journal_init=1 /management.raw $(((12288-97)*256))
qemu-img convert -c -f raw -O qcow2 /management.raw /management.qcow2
qemu-img check /management.qcow2
