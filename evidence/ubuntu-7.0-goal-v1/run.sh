set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
cd /opt/proj2/os
root=/opt/proj2/goal-v1/accept
mkdir "$root"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
sha256sum oeagent/{__main__,goal,policy,feedback,transfer,experience,core,linux,workloads,scx}.py experiments/{goal_trial,benchmark,workload}.py tests/test_goal.py configs/partial.json extensions/{oe-scx,oe_latency.bpf.o,oe_throughput.bpf.o} ../cross-app-v1/redis.json > "$root/inputs.sha256"
{
    uname -r; nproc; grep PRETTY_NAME /etc/os-release
    cat /sys/kernel/sched_ext/enable_seq
    python3 -B -m unittest discover -s tests -q
    python3 -B experiments/goal_trial.py --out "$root/trial" --transfer /opt/proj2/cross-app-v1/redis.json
    sha256sum -c "$root/inputs.sha256"
    cat /sys/kernel/sched_ext/enable_seq
    test "$(cat /sys/kernel/sched_ext/state)" = disabled
    echo DONE
} 2>&1 | tee "$root/run.log"
