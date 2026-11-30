#!/bin/zsh
# rotate.sh <worktree> <label> <rounds>: one run of each consent case per round, so each repeat follows a different prompt
set -u
O=${0:A:h}; W=$1; L=$2; N=$3
H=$(git -C $W rev-parse --short HEAD); R=$O/repeats/$L-$H; mkdir -p $R
for i in $(seq 1 $N); do for c in 110 109 111; do
  (cd $W && uv run python $O/case.py $c $R/$c-$i.json 2>/dev/null | tail -1)
done; done
echo "head at end $(git -C $W rev-parse --short HEAD) (start $H)"
