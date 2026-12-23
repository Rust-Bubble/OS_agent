set -ex
cat /etc/os-release
uname -r
cat /proc/sys/kernel/random/boot_id
redis-server --version
make -sB -C extensions matrix
python3 experiments/redis_interference.py --arm guarded --rate 200 --phase-seconds 4 --cpu 0 --client-cpu 1 --control-cpu 2 --period-us 10000 --blocks 1 --batch-floor 100 --out /results/redis
python3 experiments/check_interference.py /results/redis
cat /sys/kernel/sched_ext/state
