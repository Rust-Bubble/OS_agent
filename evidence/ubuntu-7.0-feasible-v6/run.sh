set -euo pipefail
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
export PYTHONDONTWRITEBYTECODE=1
root=/opt/proj2/feasible-v6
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
run_seed 17701 12500 rollback feasible target default
run_seed 17702 12500 feasible default rollback target
run_seed 17703 12500 default target feasible rollback
run_seed 17704 12500 target rollback default feasible
run_seed 17705 11250 feasible rollback
run_seed 17706 11250 rollback feasible
run_seed 17707 11250 feasible rollback
run_seed 17708 11250 rollback feasible
echo DONE
