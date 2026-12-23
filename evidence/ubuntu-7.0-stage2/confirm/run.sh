set -euo pipefail
sha256sum -c --quiet inputs.sha256
python3 -B experiments/paired.py --out results --prior ../../experience-v1/confirm/experience.json --seed 22601 --repeat 5 --arms native latency rules adaptive --case 6 5 20 1000 --case 6 5 8 0
sha256sum -c --quiet inputs.sha256
