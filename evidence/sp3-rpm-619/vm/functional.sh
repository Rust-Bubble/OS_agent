set -ex
cat /etc/os-release
uname -r
cat /proc/sys/kernel/random/boot_id
cat /sys/kernel/sched_ext/state
sha256sum --quiet -c /unit.sha256
make -sB -C extensions matrix
sha256sum extensions/*.bpf.o extensions/oe-scx
python3 experiments/accept_sp3.py --config configs/partial.json --functional-only --execute --seconds 2 --repeat 1 --cpus 0,1 --out /results/accept
cat /results/accept/comparison/raw.csv
cat /sys/kernel/sched_ext/state
redis-server --version
python3 experiments/redis_interference.py --arm guarded --rate 200 --phase-seconds 4 --cpu 0 --client-cpu 1 --control-cpu 2 --period-us 10000 --blocks 1 --batch-floor 100 --out /results/redis
python3 experiments/check_interference.py /results/redis
cat /sys/kernel/sched_ext/state
python3 -m unittest discover -s tests -q
