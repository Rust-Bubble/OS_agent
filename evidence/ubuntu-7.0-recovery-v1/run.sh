set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
cd /opt/proj2/os
root=/opt/proj2/recovery-v1
sha256sum oeagent/{__main__,feedback,transfer,experience,core,linux,workloads,scx}.py experiments/{application_feedback,http_service,benchmark,redis_load,redis_interference,redis_schedule}.py configs/partial.json extensions/{oe-scx,oe_throughput.bpf.o,oe_latency.bpf.o} ../cross-app-v1/redis.json > "$root/inputs.sha256"
run() {
    local batch=$1 seed=$2 floor=$3 label=$4
    local name="$batch-$label-$seed"
    local extra=(--arm feedback --transfer /opt/proj2/cross-app-v1/redis.json --backlog "$label")
    if [[ $label == default ]]; then extra=(--arm default --backlog observe); fi
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo "START $name"
    python3 experiments/application_feedback.py --service http --seed "$seed" --target-ms 2.5 --min-progress "$floor" --out "$root/$name" "${extra[@]}"
    echo "OK $name"
}
for arm in protect observe default; do run a 20202 13500 "$arm"; done
for arm in observe protect; do run b 20202 13500 "$arm"; done
for arm in default observe protect; do run new 20301 10500 "$arm"; done
for arm in protect default observe; do run new 20302 10500 "$arm"; done
for arm in observe protect default; do run new 20304 10500 "$arm"; done
sha256sum -c "$root/inputs.sha256"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
