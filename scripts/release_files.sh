#!/bin/sh
# Writes a release's files into a folder, for the release workflow to attach
# to the release:
#
#   compose.yaml, Caddyfile, footfall    the files footfall update installs
#   cloud-init.yaml                      the file a new droplet starts from
#   deploy.sha256                        the SHA-256 of each of those four
#   <image>.digest                       the digest of each of the four images
#
# Usage: sh scripts/release_files.sh <folder> footfall=sha256:<digest> \
#            footfall-browsers=sha256:<digest> footfall-python3.13=sha256:<digest> \
#            footfall-node26=sha256:<digest>
#
# The lists of files and images come from deploy/footfall, so the files this
# writes are the ones footfall update downloads and checks. The tests publish
# their fake releases with it. It checks every argument before it writes
# anything. It writes only into a folder that is new or empty.
#
# POSIX sh. CI checks it with `shellcheck --shell=sh`.

set -eu

say() {
    printf 'release_files.sh: %s\n' "$*" >&2
}

die() {
    say "$@"
    exit 1
}

usage() {
    echo "Usage: scripts/release_files.sh <folder> footfall=sha256:<digest> footfall-browsers=sha256:<digest> footfall-python3.13=sha256:<digest> footfall-node26=sha256:<digest>" >&2
    exit 2
}

# Exactly sha256: and 64 lower-case hexadecimal digits, with no second line.
valid_digest() {
    hex=${1#sha256:}
    [ "$1" = "sha256:$hex" ] || return 1
    [ "${#hex}" -eq 64 ] || return 1
    case $hex in
        *[!0123456789abcdef]*) return 1 ;;
    esac
    return 0
}

[ "$#" -gt 0 ] || usage
out=$1
shift
[ -n "$out" ] || usage
# A relative folder is the caller's, so it is made absolute before the move.
case $out in
    /*) ;;
    *) out=$PWD/$out ;;
esac
cd "$(dirname "$0")/.."

files=$(sed -n 's/^RELEASE_FILES="\(.*\)"$/\1/p' deploy/footfall)
images=$(sed -n 's/^IMAGES="\(.*\)"$/\1/p' deploy/footfall)
[ -n "$files" ] || die "deploy/footfall has no RELEASE_FILES line."
[ -n "$images" ] || die "deploy/footfall has no IMAGES line."

seen=
for arg in "$@"; do
    case $arg in
        *=*) ;;
        *) die "Give each image as <name>=sha256:<digest>, not $arg." ;;
    esac
    name=${arg%%=*}
    digest=${arg#*=}
    known=0
    for image in $images; do
        [ "$name" != "$image" ] || known=1
    done
    [ "$known" -eq 1 ] || die "$name is not one of Footfall's images."
    for image in $seen; do
        [ "$name" != "$image" ] || die "$name is named twice."
    done
    seen="$seen $name"
    valid_digest "$digest" ||
        die "The digest given for $name is not sha256: and 64 lower-case hexadecimal digits."
done
for image in $images; do
    given=0
    for name in $seen; do
        [ "$name" != "$image" ] || given=1
    done
    [ "$given" -eq 1 ] || die "No digest was given for $image."
done
if [ -e "$out" ] && [ -n "$(ls -A "$out")" ]; then
    die "$out already holds files. Give a folder that is new or empty."
fi

mkdir -p "$out"
# shellcheck disable=SC2086  # one argument for each file
(cd deploy && cp $files cloud-init.yaml "$out/")
# Run in the folder, so that each line holds the file's bare name.
# shellcheck disable=SC2086  # one argument for each file
(cd "$out" && sha256sum $files cloud-init.yaml) >"$out/deploy.sha256"
for arg in "$@"; do
    printf '%s\n' "${arg#*=}" >"$out/${arg%%=*}.digest"
done
