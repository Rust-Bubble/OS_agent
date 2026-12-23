set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
cd /opt/proj2/os
root=/opt/proj2/experience-v1
sha256sum oeagent/{__main__,experience,workloads,core,scx,linux}.py experiments/{workload,benchmark}.py configs/partial.json extensions/{oe-scx,oe_latency.bpf.o,oe_throughput.bpf.o} > "$root/confirm.sha256"
python3 -m unittest discover -s tests -q
test "$(cat /sys/kernel/sched_ext/state)" = disabled
python3 experiments/benchmark.py --backend scx --config configs/partial.json --cpus 0,1 --workers 3 --seconds 3 --repeat 3 --seed 19004 --experience "$root/check/experience.json" --out "$root/confirm"
sha256sum -c "$root/confirm.sha256"
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
