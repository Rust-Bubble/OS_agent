set -ex
cat /etc/os-release
uname -r
cat /proc/sys/kernel/random/boot_id
if test -f /sys/kernel/sched_ext/state; then cat /sys/kernel/sched_ext/state; else echo SCHED_EXT_UNAVAILABLE; fi
make -sB -C extensions matrix
sha256sum extensions/*.bpf.o extensions/oe-scx
sha256sum -c /unit.sha256 --quiet
python3 -m unittest discover -s tests -v
if test -f /sys/kernel/sched_ext/state; then cat /sys/kernel/sched_ext/state; fi
