set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
cd /opt/proj2/os
root=/opt/proj2/cross-app-v1
sha256sum oeagent/{__main__,feedback,transfer,experience,core,linux,workloads,scx}.py experiments/{application_feedback,http_service,freeze_trials,benchmark,redis_load,redis_interference,redis_schedule}.py configs/partial.json extensions/{oe-scx,oe_throughput.bpf.o,oe_latency.bpf.o} ../cross-app-v1/redis.json > "$root/inputs.sha256"
run() {
    local label=$1 seed=$2 target=$3 service=${4:-http}
    local arm=$label
    local extra=()
    if [[ $label == transfer ]]; then
        arm=feedback
        extra=(--transfer "$root/redis.json")
    fi
    local name="$service-$target-$label-$seed"
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo "START $name"
    python3 experiments/application_feedback.py --service "$service" --arm "$arm" --seed "$seed" --target-ms "$target" --out "$root/$name" "${extra[@]}"
    echo "OK $name"
}
for arm in transfer feedback rules latency default throughput; do run "$arm" 20101 2.5; done
for arm in throughput default latency rules feedback transfer; do run "$arm" 20102 2.5; done
run feedback 20103 15
run transfer 20103 15
run transfer 20104 15
run feedback 20104 15
run rules 20105 2.5 redis
sha256sum -c "$root/inputs.sha256"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
