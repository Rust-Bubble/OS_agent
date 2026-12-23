set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
cd /opt/proj2/os
root=/opt/proj2/application-v1
sha256sum oeagent/{__main__,feedback,core,linux,workloads,scx}.py experiments/{application_feedback,benchmark,redis_load,redis_interference,redis_schedule}.py configs/partial.json extensions/{oe-scx,oe_throughput.bpf.o,oe_latency.bpf.o} > "$root/inputs.sha256"
redis-server --version
run_seed() {
    seed=$1
    shift
    for arm in "$@"; do
        test "$(cat /sys/kernel/sched_ext/state)" = disabled
        echo "$arm $seed"
        python3 experiments/application_feedback.py --seed "$seed" --arm "$arm" --out "$root/$arm-$seed"
    done
}
run_seed 19101 feedback default throughput rules latency
run_seed 19102 latency rules throughput default feedback
sha256sum -c "$root/inputs.sha256"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
