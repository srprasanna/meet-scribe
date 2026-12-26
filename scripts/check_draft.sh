#!/usr/bin/env bash
# Stops unless release $RELEASE_ID is a draft and the only release for $TAG. `gh release upload`
# finds a release by its tag, so another one with that tag could get the files instead.
set -euo pipefail
found=$(gh api --paginate "repos/$GITHUB_REPOSITORY/releases?per_page=100" \
  --jq '.[] | select(.tag_name == env.TAG) | "\(.id) \(.draft)"' < /dev/null | tr -d '\r')
if [ "$found" != "$RELEASE_ID true" ]; then
  echo "::error::$TAG has been published, or has another release than this run's draft"
  exit 1
fi
