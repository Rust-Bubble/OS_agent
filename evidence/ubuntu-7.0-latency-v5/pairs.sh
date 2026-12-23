set -euo pipefail
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
export PYTHONDONTWRITEBYTECODE=1
cd /opt/proj2/latency-v5
for seed in 17501 17502 17503 17504; do
  order='before after'
  if (( seed % 2 == 0 )); then order='after before'; fi
  for variant in $order; do
    src=/opt/proj2/os
    if [ "$variant" = before ]; then src=/opt/proj2/overhead-v4/before; fi
    dest=/opt/proj2/latency-v5/$variant-$seed
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo "$variant $seed"
    (cd "$src" && python3 experiments/redis_interference.py --seed "$seed" --arm guarded --sample-hz 50 --phase-seconds 4 --out "$dest")
    python3 /opt/proj2/os/experiments/check_interference.py "$dest" > "$dest/verified.log"
  done
done
echo DONE
