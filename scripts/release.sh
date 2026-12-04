#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: $0 {patch|minor|major} [--dry-run] [--notes TEXT]"
}

if [[ ${1:-} == --help ]]; then
  usage
  exit 0
fi
case ${1:-} in
  patch|minor|major) bump=$1 ;;
  *) usage >&2; exit 2 ;;
esac
shift
dry_run=false
unset release_notes
while (( $# )); do
  case $1 in
    --dry-run) dry_run=true ;;
    --notes)
      if (( $# < 2 )); then usage >&2; exit 2; fi
      release_notes=$2
      shift
      ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done

cd "$(dirname "$0")/.."
git fetch --no-tags origin refs/heads/main
commit=$(git rev-parse 'FETCH_HEAD^{commit}')
tags=$(git ls-remote --tags --refs --sort=-version:refname origin 'v*')
major=0
minor=0
patch=0
while read -r _ ref; do
  if [[ $ref =~ ^refs/tags/v([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]; then
    major=$((10#${BASH_REMATCH[1]}))
    minor=$((10#${BASH_REMATCH[2]}))
    patch=$((10#${BASH_REMATCH[3]}))
    break
  fi
done <<< "$tags"

case $bump in
  patch) patch=$((patch + 1)) ;;
  minor) minor=$((minor + 1)); patch=0 ;;
  major) major=$((major + 1)); minor=0; patch=0 ;;
esac
tag="v$major.$minor.$patch"
echo "$tag at $(git show -s --format='%h %s' "$commit") (origin/main)"
if [[ $dry_run == true ]]; then
  exit 0
fi

if [[ -z ${release_notes+x} && -t 0 ]]; then
  notes_dir=$(mktemp -d)
  trap 'rm -rf -- "$notes_dir"' EXIT
  notes_file="$notes_dir/release-notes.md"
  touch "$notes_file"
  echo "Save and close the file to release. Leave it empty for generated notes only."
  editor=$(git var GIT_EDITOR)
  sh -c "$editor \"\$1\"" release-editor "$notes_file"
  release_notes=$(cat "$notes_file")
fi

source_ref=$commit
if [[ -n ${release_notes:-} ]]; then
  git tag -a --cleanup=whitespace -m "$release_notes" "$tag" "$commit"
  source_ref="refs/tags/$tag"
fi
git push --no-follow-tags origin "$source_ref:refs/tags/$tag"
