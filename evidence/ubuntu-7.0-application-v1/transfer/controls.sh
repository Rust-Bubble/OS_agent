set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
cd /opt/proj2/os
root=/opt/proj2/application-v1/transfer
sha256sum -c "$root/inputs.sha256"
run() {
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo "$1 $2"
    python3 experiments/application_feedback.py --arm "$1" --seed "$2" --out "$root/$1-$2"
}
run rules 19104
run latency 19104
run default 19104
run default 19105
run latency 19105
run rules 19105
sha256sum -c "$root/inputs.sha256"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
