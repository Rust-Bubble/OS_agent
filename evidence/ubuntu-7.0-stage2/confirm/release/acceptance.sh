set -euo pipefail
sha256sum -c --quiet inputs.sha256
cat /sys/kernel/sched_ext/{state,enable_seq}
python3 -B -m unittest discover -s tests -q
python3 -B experiments/goal_trial.py --sampling adaptive --out ../confirm/recheck > ../confirm/recheck.log
cat /sys/kernel/sched_ext/{state,enable_seq}
echo DONE
