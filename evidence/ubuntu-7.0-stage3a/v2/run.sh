set -euo pipefail
sha256sum --quiet -c inputs.sha256
sha256sum --quiet -c binaries.sha256
python3 -B experiments/learning_trial.py --out results
