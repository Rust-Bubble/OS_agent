set -euo pipefail
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
export PYTHONDONTWRITEBYTECODE=1
cd /opt/proj2/os
for seed in 17604 17603 17602 17601; do
  order='default target'
  if (( seed % 2 == 0 )); then order='target default'; fi
  for arm in $order; do
    dest=/opt/proj2/latency-v5/$arm-$seed
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo "$arm $seed"
    python3 experiments/redis_interference.py --seed "$seed" --arm "$arm" --sample-hz 50 --phase-seconds 4 --batch-floor 12500 --out "$dest"
    python3 experiments/check_interference.py "$dest" > "$dest/verified.log"
  done
done
echo DONE
