#!/bin/zsh
# rotate.sh <worktree> <label> <rounds> [cases...]: one run of each case per round, so each repeat follows a different prompt
set -u
O=${0:A:h}; W=$1; L=$2; N=$3; shift 3
C=($@); (( $#C )) || C=(132 133 105 127 128 129)
H=$(git -C $W rev-parse --short HEAD); R=$O/repeats/$L-$H; mkdir -p $R
n=$(ls $R | wc -l)
for i in $(seq 1 $N); do for c in $C; do
  (cd $W && uv run python $O/case.py $c $R/$c-$((n + i)).json 2>/dev/null | tail -1)
done; done
echo "head at end $(git -C $W rev-parse --short HEAD) (start $H)"
