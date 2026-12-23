set -euo pipefail
sha256sum -c --quiet inputs.sha256
python3 -B experiments/paired.py --out results --prior ../../experience-v1/confirm/experience.json --seed 22441 --repeat 3 --arms native throughput latency rules memory lean adaptive --case 4 4 0 0 --case 4 4 5 0 --case 4 4 25 0
sha256sum -c --quiet inputs.sha256
