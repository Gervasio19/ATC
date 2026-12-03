#!/usr/bin/env bash
# Release safety checks for tag $TAG in repository $GH_REPO (needs the gh CLI and GH_TOKEN with contents: read).
# Run before the expensive builds (release.yml "preflight") and again just before publishing ("publish"),
# because another release could have been published while the builds were running. It only reads; it never
# creates, edits or deletes a release or tag.
#
#   1. No release (published, or draft if visible to the token) exists for $TAG.
#   2. $TAG matches the version in the code (tools/check_version.py --tag).
#   3. $TAG is newer, by Semantic Versioning precedence, than every published stable release.
set -euo pipefail
: "${TAG:?TAG is required}" "${GH_REPO:?GH_REPO is required}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"

# 1. Existing release for this tag. A 404 means "none"; any other API error stops the release (fail closed).
if lookup="$(gh api "repos/$GH_REPO/releases/tags/$TAG" --jq '.html_url' 2>&1)"; then
  echo "::error::A release for $TAG already exists ($lookup). Releases are never overwritten; publish a new version tag instead."
  exit 1
elif [[ "$lookup" != *"HTTP 404"* ]]; then
  echo "::error::Could not check for an existing release of $TAG: $lookup"
  exit 1
fi
all_tags="$(gh release list --repo "$GH_REPO" --limit 1000 --json tagName --jq '.[].tagName')"
if grep -qxF -- "$TAG" <<<"$all_tags"; then
  echo "::error::A release (possibly a draft) for $TAG already exists. Remove the draft by hand or use a new version tag."
  exit 1
fi
echo "No existing release for $TAG."

# 2 + 3. Version matches the code and is newer than all published stable releases.
mapfile -t stable_tags < <(gh release list --repo "$GH_REPO" --limit 1000 --exclude-drafts --exclude-pre-releases \
  --json tagName --jq '.[].tagName')
echo "Published stable releases: ${stable_tags[*]:-(none)}"
"$PYTHON" "$ROOT/tools/check_version.py" --tag "$TAG" --published-stable-tags "${stable_tags[@]}"
echo "Release preflight passed for $TAG."
