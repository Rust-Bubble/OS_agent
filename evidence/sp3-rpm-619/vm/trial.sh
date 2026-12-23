set -euo pipefail
cat /etc/os-release
uname -r
if [ "$(uname -r)" = 6.6.0-145.3.45.176.oe2403sp3.x86_64 ]; then
  rpm --import /etc/pki/rpm-gpg/RPM-GPG-KEY-openEuler
  rpm -K /rpms/sp3/*.rpm
  dnf -q --disablerepo='*' --setopt=localpkg_gpgcheck=1 --setopt=install_weak_deps=False -y install /rpms/sp3/*.rpm
  rpm --import /rpms/fedora/fedora44.asc
  rpm -q kmod cpio dracut systemd
  exec /bin/bash /deploy.sh
fi
test "$(uname -r)" = 6.19.10-300.fc44.x86_64
sha256sum /boot/vmlinuz-$(uname -r)
grep -E 'CONFIG_(SCHED_CLASS_EXT|DEBUG_INFO_BTF)=' /boot/config-$(uname -r)
modprobe virtio_net
cat /proc/modules | grep virtio_net
exec /bin/bash /functional.sh
