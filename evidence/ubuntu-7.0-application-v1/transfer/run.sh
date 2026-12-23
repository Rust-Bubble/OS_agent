set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/proj2/redis-local/usr/bin:$PATH
export LD_LIBRARY_PATH=/opt/proj2/redis-local/usr/lib/x86_64-linux-gnu
cd /opt/proj2/os
root=/opt/proj2/application-v1/transfer
sha256sum oeagent/{__main__,feedback,experience,core,linux,workloads,scx}.py experiments/{application_feedback,benchmark,redis_load,redis_interference,redis_schedule}.py configs/partial.json extensions/{oe-scx,oe_throughput.bpf.o,oe_latency.bpf.o} > "$root/inputs.sha256"
run() {
    name=$1
    seed=$2
    shift 2
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo "$name $seed"
    python3 experiments/application_feedback.py --arm feedback --seed "$seed" --out "$root/$name-$seed" "$@"
}
run train 19103 --feedback-memory "$root/train.json"
if ! test -s "$root/train.json"; then run train 19106 --feedback-memory "$root/train.json"; fi
test -s "$root/train.json"
cp "$root/train.json" "$root/a.json"
cp "$root/train.json" "$root/b.json"
run memory 19104 --feedback-memory "$root/a.json"
run feedback 19104
run feedback 19105
run memory 19105 --feedback-memory "$root/b.json"
sha256sum -c "$root/inputs.sha256"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
