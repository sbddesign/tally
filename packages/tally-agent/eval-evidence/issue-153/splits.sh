#!/bin/zsh
# splits.sh <worktree> <outdir>: uncached test and train gate runs at the default 16k.
set -u
W=$1; O=$2; mkdir -p $O; cd $W
H=$(git rev-parse --short HEAD)
for s in test train; do
  echo "== $s start $(date +%FT%T)" >> $O/summary.txt
  TALLY_AGENT_REPORTS_DIR=$O uv run tally-agent eval --split $s > $O/$s.log 2>&1
  echo "exit $? end $(date +%FT%T)" >> $O/summary.txt
  grep -E '^SCORE|report' $O/$s.log >> $O/summary.txt
done
echo "head at end $(git rev-parse --short HEAD) (start $H)" >> $O/summary.txt
