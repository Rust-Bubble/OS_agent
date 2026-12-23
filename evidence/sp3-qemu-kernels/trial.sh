set -ex
cat /etc/os-release
uname -a
cat /proc/cmdline
cat /proc/sys/kernel/random/boot_id
cat /sys/fs/cgroup/cgroup.controllers
rpm -q libbpf clang gcc python3
make -sB -C extensions matrix
sha256sum extensions/*.bpf.o extensions/oe-scx
if ! test -f /sys/kernel/sched_ext/state; then
  rc=0
  python3 experiments/accept_sp3.py --functional-only --config configs/partial.json || rc=$?
  test "$rc" = 2
  echo SP3_NO_SCX_CONFIRMED
  python3 -m oeagent run --offline --backend dry-run --samples 2 --interval .25
  exit 0
fi
python3 experiments/accept_sp3.py --config configs/partial.json --functional-only --execute --seconds 2 --repeat 1 --cpus 0,1 --out /results/accept
cat /results/accept/comparison/raw.csv
cat /sys/kernel/sched_ext/state
