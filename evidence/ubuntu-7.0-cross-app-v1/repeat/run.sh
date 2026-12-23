set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
cd /opt/proj2/os
root=/opt/proj2/cross-app-v1/repeat
sha256sum oeagent/{__main__,feedback,transfer,experience,core,linux,workloads,scx}.py experiments/{application_feedback,http_service,freeze_trials,benchmark,redis_load,redis_interference,redis_schedule}.py configs/partial.json extensions/{oe-scx,oe_throughput.bpf.o,oe_latency.bpf.o} ../cross-app-v1/repeat/redis.json > "$root/inputs.sha256"
run() {
    local label=$1 seed=$2 target=$3 service=${4:-http}
    local arm=$label
    local extra=()
    if [[ $label == transfer ]]; then
        arm=feedback
        extra=(--transfer "$root/redis.json")
    fi
    local name="$round-$service-$target-$label-$seed"
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo "START $name"
    python3 experiments/application_feedback.py --service "$service" --arm "$arm" --seed "$seed" --target-ms "$target" --out "$root/$name" "${extra[@]}"
    echo "OK $name"
}
round=a
for arm in transfer feedback latency rules; do run "$arm" 20202 2.5; done
round=b
for arm in rules latency feedback transfer; do run "$arm" 20202 2.5; done
round=c
run rules 20205 2.5 redis
sha256sum -c "$root/inputs.sha256"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
