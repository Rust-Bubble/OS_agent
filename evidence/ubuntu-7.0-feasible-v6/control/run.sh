set -euo pipefail
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
export PYTHONDONTWRITEBYTECODE=1
root=/opt/proj2/feasible-v6/control
cd /opt/proj2/os
run_seed() {
    seed=$1
    floor=$2
    shift 2
    for arm in "$@"; do
        out=$root/$arm-$seed
        test "$(cat /sys/kernel/sched_ext/state)" = disabled
        echo "$arm $seed $floor"
        python3 experiments/redis_interference.py --seed "$seed" --arm "$arm" --sample-hz 50 --phase-seconds 4 --batch-floor "$floor" --out "$out"
        python3 experiments/check_interference.py "$out" > "$root/$arm-$seed.check"
    done
    python3 experiments/check_interference.py "$root"/*-"$seed" > "$root/$seed.verified"
    echo "verified $seed"
}
run_seed 17801 12500 protect feasible
run_seed 17802 12500 feasible protect
run_seed 17803 12500 feasible protect
run_seed 17804 12500 protect feasible
run_seed 17805 11250 feasible protect
run_seed 17806 11250 protect feasible
run_seed 17807 11250 protect feasible
run_seed 17808 11250 feasible protect
echo DONE
