set -euo pipefail
for seed in 31201 31202 31203 31204 31205; do
    arms=(baseline candidate)
    if ((seed % 2 == 0)); then arms=(candidate baseline); fi
    for arm in "${arms[@]}"; do
        echo "$arm $seed"
        (cd "$arm" && python3 -B -c 'import sys; sys.path.insert(0,"experiments"); from http_learning import exercise,Path; exercise(Path("results").resolve(),"latency",int(sys.argv[1]),"learn")' "$seed")
    done
done
cat /sys/kernel/sched_ext/{state,enable_seq}
test "$(cat /sys/kernel/sched_ext/state)" = disabled
echo DONE
