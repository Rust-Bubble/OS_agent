set -euo pipefail
set -x
cat /etc/os-release
uname -r
ver=6.19.10-300.fc44.x86_64
if [ "$(uname -r)" = "$ver" ]; then
  grep -E 'CONFIG_(SCHED_CLASS_EXT|DEBUG_INFO_BTF)=' /boot/config-$ver
  sha256sum /boot/vmlinuz-$ver
  exec /bin/bash /functional.sh
fi
cd /rpms/fedora
echo 'a69aebcfe61ed91a593926dd008a5178e0a84dff04b3700cf25b4d92032c4b6d  kernel-core-6.19.10-300.fc44.x86_64.rpm
97c409946fa6eeaf5d026bdb214a709d40a7a9204a3efb38ff23a59f518239d3  kernel-modules-core-6.19.10-300.fc44.x86_64.rpm' | sha256sum -c -
rpm -Kv ./*.rpm
mkdir -p /boot
for f in /boot/vmlinuz-$ver /boot/config-$ver /lib/modules/$ver; do test ! -e "$f"; done
staging=$(mktemp -d /usr/lib/modules/.proj2.XXXXXX)
cd "$staging"
for f in /rpms/fedora/*.rpm; do
 rpm2cpio "$f" | cpio -id --quiet --no-absolute-filenames "./lib/modules/$ver/*"
done
test -s lib/modules/$ver/vmlinuz
grep -qx 'CONFIG_SCHED_CLASS_EXT=y' lib/modules/$ver/config
mv "lib/modules/$ver" /usr/lib/modules/
install -m 0644 /lib/modules/$ver/config /boot/config-$ver
install -m 0600 /lib/modules/$ver/vmlinuz /boot/vmlinuz-$ver
cd /
rmdir "$staging/lib/modules" "$staging/lib" "$staging"
depmod -a "$ver"
sha256sum /boot/vmlinuz-$ver
ls -lh /lib/modules/$ver/modules.dep /boot/
