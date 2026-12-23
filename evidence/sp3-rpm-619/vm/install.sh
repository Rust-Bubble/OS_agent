set -ex
cat /etc/os-release
uname -r
ver=6.19.10-300.fc44.x86_64
if [ "$(uname -r)" = "$ver" ]; then
  rpm -q kernel-core kernel-modules-core
  grep -E 'CONFIG_(SCHED_CLASS_EXT|DEBUG_INFO_BTF)=' /lib/modules/$ver/config
  exec /bin/bash /functional.sh
fi
rpm --import /etc/pki/rpm-gpg/RPM-GPG-KEY-openEuler
rpm -K /rpms/sp3/*.rpm
dnf -q --disablerepo='*' --setopt=localpkg_gpgcheck=1 --setopt=install_weak_deps=False -y install /rpms/sp3/*.rpm
rpm -q systemd dracut kmod grubby
rpm --import /rpms/fedora/fedora44.asc
rpm -Kv /rpms/fedora/*.rpm
dnf --disablerepo='*' --setopt=localpkg_gpgcheck=1 --setopt=install_weak_deps=False -y install /rpms/fedora/*.rpm
rpm -q kernel-core kernel-modules-core
ls -lh /boot/
ls -lh /lib/modules/$ver/vmlinuz
sha256sum /lib/modules/$ver/vmlinuz
grep -E 'CONFIG_(SCHED_CLASS_EXT|DEBUG_INFO_BTF)=' /lib/modules/$ver/config
