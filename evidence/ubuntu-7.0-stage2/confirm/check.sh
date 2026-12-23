set -euo pipefail
for i in {1..30}; do
  if test -f ../validation/results/complete.json; then break; fi
  sleep 2
done
test -f ../validation/results/complete.json
test "$(cat /sys/kernel/sched_ext/state)" = disabled
bash run.sh
python3 -B experiments/goal_trial.py --sampling adaptive --out goals > goals.log
