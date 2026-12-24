#!/usr/bin/env bash
# The release notes for a version: the "### Highlights" of its CHANGELOG.md section, a link to
# the full list, and how to install it. Prints nothing when the section has no Highlights.
#
#   scripts/release-notes.sh <version> [repo]
set -euo pipefail

VERSION="$1"
REPO="${2:-epheterson/car-command}"
base=${VERSION%%-*}
HERE="$(cd "$(dirname "$0")/.." && pwd)"

highlights=$(awk -v v="$base" '
    index($0, "## [" v "]") == 1 {s=1; next}
    s && (/^## \[/ || /^\[[^]]+\]: /) {exit}
    s && /^### / {h=($0 == "### Highlights"); next}
    s && h' "$HERE/CHANGELOG.md" | sed '/./,$!d')
[ -n "$highlights" ] || exit 0

cat <<NOTES
$highlights

Everything in this release: [CHANGELOG.md](https://github.com/$REPO/blob/v$VERSION/CHANGELOG.md)

\`\`\`sh
docker pull ghcr.io/$(echo "$REPO" | tr A-Z a-z):$VERSION
\`\`\`

Upgrading: [docs/install.md](https://github.com/$REPO/blob/v$VERSION/docs/install.md#upgrades)
NOTES
