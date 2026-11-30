#!/bin/sh
# Vercel "Ignored Build Step", run from site/ (the project's root directory).
# Exit 0 skips the deployment, exit 1 builds. Build only when something under site/ changed since the last
# deployed commit; build whenever that cannot be determined (first deploy, shallow clone without the commit).
if [ -z "$VERCEL_GIT_PREVIOUS_SHA" ] || ! git cat-file -e "$VERCEL_GIT_PREVIOUS_SHA^{commit}" 2>/dev/null; then
  echo "No previous deployed commit available: building."
  exit 1
fi
if git diff --quiet "$VERCEL_GIT_PREVIOUS_SHA" HEAD -- .; then
  echo "No changes under site/ since $VERCEL_GIT_PREVIOUS_SHA: skipping."
  exit 0
fi
echo "site/ changed: building."
exit 1
