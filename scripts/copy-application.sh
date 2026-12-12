#!/bin/sh
# Assemble the runnable application bundle from source files.
set -eu
source_directory=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
destination_directory=${1:?Usage: copy-application.sh DESTINATION}

mkdir -p "$destination_directory"
for file in Dockerfile .dockerignore README.md LICENSE; do
    install -m 644 "$source_directory/$file" "$destination_directory/$file"
done
for directory in core runtime runtime/tools docs; do
    mkdir -p "$destination_directory/$directory"
    for file in "$source_directory/$directory/"*; do
        [ -f "$file" ] || continue
        install -m 644 "$file" "$destination_directory/$directory/$(basename "$file")"
    done
done
# An interrupted build must not look installable before its files are complete.
install -m 755 "$source_directory/core/main.py" "$destination_directory/agentbox"
