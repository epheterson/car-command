#!/usr/bin/env bash
# A release in two steps, so nothing reaches main, the tag or the image before the public CI
# has passed on the exact commit that will ship.
#
#   scripts/release.sh check          everything that can be checked here: a clean tree, the version
#                                     and its dated CHANGELOG section with Highlights, the formatters at the versions
#                                     CI pins, every test suite, and the public snapshot (secrets,
#                                     the maintainer's private words, no session links)
#   scripts/release.sh stage          check, then put the snapshot on the public repo as one commit on
#                                     top of its main, or of rc/<version> when that is already up, pushed
#                                     to the branch rc/<version> (never main):
#                                     tests and install path run there; this waits for both
#   scripts/release.sh ship           opens a pull request from rc/<version>, its text the release notes,
#                                     and squash-merges it once main's required checks pass (nobody
#                                     bypasses them); the release workflow tags the merge, builds the
#                                     image and drafts the release, which the maintainer publishes
#
# REPO (default epheterson/car-command) names the public repository.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
REPO="${REPO:-epheterson/car-command}"
WORK="${TMPDIR:-/tmp}/cc-release"
VERSION=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$HERE/stack/web/version.py")
say() { printf '\n== %s\n' "$*"; }
die() { printf 'release: %s\n' "$*" >&2; exit 1; }

check() {
    cd "$HERE"
    say "clean tree, version $VERSION"
    [ -z "$(git status --porcelain)" ] || die "the tree has changes; commit or drop them first"
    grep -Eq "^## \[$VERSION\] - [0-9]{4}-[0-9]{2}-[0-9]{2}$" CHANGELOG.md || die "CHANGELOG.md has no dated section for $VERSION"
    [ -n "$(scripts/release-notes.sh "$VERSION" "$REPO")" ] || die "CHANGELOG.md's $VERSION section has no ### Highlights (they are the release notes)"

    say "formatters at the versions CI pins"
    pins=$(sed -n 's/.*pip install \(black==[^ ]*\) \(ruff==[^ ]*\).*/\1 \2/p' .github/workflows/test.yml | head -1)
    [ -n "$pins" ] || die "no black/ruff pins found in .github/workflows/test.yml"
    venv="$WORK/fmt-$(echo "$pins" | tr ' =' '-_')"
    [ -x "$venv/bin/black" ] || { python3 -m venv "$venv" && "$venv/bin/pip" install -q $pins; }
    "$venv/bin/black" --check -q . || die "black would reformat files: run $venv/bin/black ."
    "$venv/bin/ruff" check -q . || die "ruff finds problems: $venv/bin/ruff check . --fix"

    say "test suites"
    (cd stack/web && python3 -m pytest -q -p no:cacheprovider) | tail -1
    (cd stack/maps && python3 -m pytest -q -p no:cacheprovider) | tail -1
    (cd stack/driveway && python3 -m pytest -q -p no:cacheprovider) | tail -1
    (cd stack/cc && python3 -m pytest -q -p no:cacheprovider) | tail -1
    (cd stack/aio && python3 -m pytest -q -p no:cacheprovider) | tail -1

    say "the public snapshot"
    rm -rf "$WORK/snapshot"
    bash scripts/publish-snapshot.sh "$WORK/snapshot" "$REPO" >/dev/null
    if git -C "$WORK/snapshot" log --format=%B | grep -qiE 'claude\.ai/code|Claude-Session'; then die "a session link in the snapshot's message"; fi
    echo "snapshot ok: $(git -C "$WORK/snapshot" ls-files | wc -l | tr -d ' ') files"
}

stage() {
    check
    say "staging $VERSION on $REPO as rc/$VERSION"
    rm -rf "$WORK/public"
    git clone -q "https://github.com/$REPO.git" "$WORK/public"
    cd "$WORK/public"
    git fetch -q "$WORK/snapshot" main
    tree=$(git rev-parse 'FETCH_HEAD^{tree}')
    [ "$tree" != "$(git rev-parse 'origin/main^{tree}')" ] || die "the public main already has this tree"
    an=$(git log -1 --format=%an FETCH_HEAD) ae=$(git log -1 --format=%ae FETCH_HEAD)
    # A candidate already staged gets one more commit, so its pull request and the review on it stay open
    # (deleting the branch closes them); one begun on an older main starts over.
    parent=origin/main
    if git rev-parse -q --verify "origin/rc/$VERSION" >/dev/null; then
        if git merge-base --is-ancestor origin/main "origin/rc/$VERSION"; then
            parent="origin/rc/$VERSION"
            [ "$tree" != "$(git rev-parse "$parent^{tree}")" ] || die "rc/$VERSION already has this tree"
        else
            git push -q origin --delete "rc/$VERSION"
        fi
    fi
    sha=$(GIT_AUTHOR_NAME="$an" GIT_AUTHOR_EMAIL="$ae" GIT_COMMITTER_NAME="$an" GIT_COMMITTER_EMAIL="$ae" git commit-tree "$tree" -p "$parent" -m "Car Command $VERSION")
    git push -q origin "$sha:refs/heads/rc/$VERSION"  # the candidate branch only, never main
    echo "$sha" > "$WORK/staged"
    wait_ci "$sha"
    echo "staged $sha; scripts/release.sh ship moves main to it"
}

wait_ci() {
    local sha=$1 left=180 r
    say "waiting for tests and install path on ${sha:0:7}"
    while [ $left -gt 0 ]; do
        r=$(gh run list -R "$REPO" -L 30 --json name,status,conclusion,headSha -q ".[] | select(.headSha==\"$sha\") | select(.name==\"tests\" or .name==\"install path\") | \"\(.name)=\(.status)/\(.conclusion)\"" | sort -u | tr '\n' ' ')
        if [ "$(echo "$r" | wc -w)" -ge 2 ] && ! echo "$r" | grep -qE 'in_progress|queued|pending|waiting'; then break; fi
        sleep 20; left=$((left - 1))
    done
    echo "$r"
    echo "$r" | grep -q 'tests=completed/success' && echo "$r" | grep -q 'install path=completed/success' || die "the public CI did not pass; see gh run list -R $REPO"
}

ship() {
    [ -s "$WORK/staged" ] || die "nothing staged: scripts/release.sh stage first"
    sha=$(cat "$WORK/staged")
    cd "$WORK/public"
    git fetch -q origin
    git merge-base --is-ancestor origin/main "$sha" || die "the public main moved since staging; stage again"
    pr=$(gh pr list -R "$REPO" --base main --head "rc/$VERSION" --state open --json number -q '.[0].number // empty')
    if [ -z "$pr" ]; then
        # the notes of what was staged, not of what this checkout holds by now
        rm -rf "$WORK/tree" && mkdir "$WORK/tree"
        git archive "$sha" CHANGELOG.md scripts/release-notes.sh | tar -x -C "$WORK/tree"
        "$WORK/tree/scripts/release-notes.sh" "$VERSION" "$REPO" > "$WORK/notes.md"
        gh pr create -R "$REPO" --base main --head "rc/$VERSION" --title "Car Command $VERSION" --body-file "$WORK/notes.md" >/dev/null
        pr=$(gh pr list -R "$REPO" --base main --head "rc/$VERSION" --state open --json number -q '.[0].number')
    fi
    say "pull request #$pr: waiting for main's required checks on ${sha:0:7}"
    wait_mergeable "$pr"
    # the wait can take an hour, and a squash onto a newer main would carry changes nobody staged
    git fetch -q origin
    git merge-base --is-ancestor origin/main "$sha" || die "the public main moved while the checks ran; stage again"
    gh pr merge "$pr" -R "$REPO" --squash --match-head-commit "$sha" --subject "Car Command $VERSION" --body ""
    git fetch -q origin
    [ "$(git rev-parse 'origin/main^{tree}')" = "$(git rev-parse "$sha^{tree}")" ] || die "main is not what was staged; look before publishing the draft"
    # The workflow starts by itself only when version.py changed in the merge; a second commit of the
    # same version (a fix staged after the first) needs it started by hand.
    main=$(git rev-parse origin/main)
    sleep 15
    if ! gh api "repos/$REPO/git/ref/tags/v$VERSION" >/dev/null 2>&1 && [ -z "$(gh run list -R "$REPO" --workflow release.yml -L 1 --json headSha,status -q ".[] | select(.headSha==\"$main\") | .status")" ]; then
        gh workflow run release.yml -R "$REPO" --ref main
    fi
    echo "the release workflow tags v$VERSION, builds the image and drafts the release:"
    echo "  https://github.com/$REPO/releases"
}

wait_mergeable() {
    # CLEAN is GitHub's word for: every rule on main is met and no check is failing or still running.
    # A check run says how it ended in .conclusion, a commit status in .state. gh prints a hint on every
    # call, so its stderr is kept aside and shown only when a call fails.
    local pr=$1 left=180 state open told=0 unread=0
    while [ $left -gt 0 ]; do
        state=$(gh pr view "$pr" -R "$REPO" --json mergeStateStatus,statusCheckRollup -q 'if any(.statusCheckRollup[]; .conclusion == "FAILURE" or .conclusion == "CANCELLED" or .conclusion == "TIMED_OUT" or .conclusion == "ACTION_REQUIRED" or .conclusion == "STARTUP_FAILURE" or .conclusion == "STALE" or .state == "FAILURE" or .state == "ERROR") then "FAILED" else .mergeStateStatus end' 2>"$WORK/gh.err") || {
            cat "$WORK/gh.err" >&2; state=UNREAD; unread=$((unread + 1))
            [ $unread -lt 5 ] || die "GitHub could not be read five times in a row: https://github.com/$REPO/pull/$pr"
        }
        [ "$state" = UNREAD ] || unread=0
        case "$state" in
            CLEAN) return 0 ;;
            BLOCKED)
                # main asks for every review comment to be resolved; say so once, or the wait looks like slow checks
                open=$(gh api graphql -F pr="$pr" -f owner="${REPO%/*}" -f name="${REPO#*/}" -f query='query($owner:String!,$name:String!,$pr:Int!){repository(owner:$owner,name:$name){pullRequest(number:$pr){reviewThreads(first:100){nodes{isResolved}}}}}' -q '[.data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved | not)] | length' 2>/dev/null) || open=0
                [ "$open" = 0 ] || [ "$open" = "$told" ] || say "$open open review comments hold the merge: https://github.com/$REPO/pull/$pr/files"
                told=$open ;;
            FAILED) die "a check failed on https://github.com/$REPO/pull/$pr" ;;
        esac
        sleep 20; left=$((left - 1))
    done
    die "still $state after an hour: https://github.com/$REPO/pull/$pr"
}

case "${1:-}" in
    check) check ;;
    stage) stage ;;
    ship) ship ;;
    *) sed -n '2,18p' "$0"; exit 2 ;;
esac
