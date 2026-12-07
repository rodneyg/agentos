#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    printf 'Usage: %s <repo-dir>\n' "${0##*/}" >&2
    exit 2
fi

hooks_dir=$(CDPATH='' cd -P -- "$(dirname -- "$0")/git-hooks" && pwd -P)
if [ ! -x "$hooks_dir/pre-commit" ]; then
    printf 'Git guard hook is missing or not executable: %s\n' "$hooks_dir/pre-commit" >&2
    exit 1
fi

repo_dir=$(CDPATH='' cd -P -- "$1" && pwd -P)
if ! prefix=$(git -C "$repo_dir" rev-parse --show-prefix 2>/dev/null) ||
    [ -n "$prefix" ] ||
    [ "$(git -C "$repo_dir" rev-parse --is-inside-work-tree)" != true ]; then
    printf 'Expected the root of a Git working tree: %s\n' "$repo_dir" >&2
    exit 1
fi

git -C "$repo_dir" config --local core.hooksPath "$hooks_dir"
