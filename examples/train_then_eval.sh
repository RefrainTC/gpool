#!/bin/bash
# Train, then evaluate, each step queueing for a GPU. Run it in the background and walk away:
#   nohup examples/train_then_eval.sh exp7 > logs/exp7.log 2>&1 &
#
# --requeue  training resumes on its own if a lent GPU is taken back (see resumable_train.py)
# --key      running the script twice doesn't start a second copy: the duplicate exits with code 5
# set -e     evaluation starts only if training succeeded
#
# If the training was started somewhere else (another agent, another session), wait for its lease instead:
#   gpool run -g 1 --after L1a2b3c --after-ok -m "eval" -- python3 eval.py
set -euo pipefail
RUN="${1:?usage: $0 RUN_NAME}"
cd "$(dirname "$0")/.."

gpool run -g 1 --wait --requeue --key "$RUN-train" -m "train $RUN" --hours 2 -- \
  python3 examples/resumable_train.py --ckpt-dir "runs/$RUN" --steps 300

gpool run -g 1 --wait --key "$RUN-eval" -m "eval $RUN" --hours 0.5 -- \
  python3 -c 'import json, sys; c = json.load(open(sys.argv[1])); print("eval: checkpoint at step", c["step"], "loss", round(c["loss"], 4))' \
  "runs/$RUN/checkpoint.json"
