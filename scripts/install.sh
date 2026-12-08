#!/bin/sh
set -eu
# Resolve the source root, independent of the caller's working directory.
source_directory=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
build_directory="$source_directory/.build"
install_directory="$HOME/.local/lib/agentbox"
command_path="$HOME/.local/bin/agentbox"

# Check for a conflicting command before changing the installed application.
if [ -e "$command_path" ] || [ -L "$command_path" ]; then
    if [ "$(readlink "$command_path" || true)" != "$install_directory/agentbox" ]; then
        echo "Already exists: $command_path" >&2
        exit 1
    fi
fi

if [ ! -x "$build_directory/agentbox" ]; then
    echo "No built Agentbox found in $build_directory. Run make build or make install first." >&2
    exit 1
fi

if [ -e "$install_directory" ] || [ -L "$install_directory" ]; then
    if [ -L "$install_directory" ] || [ ! -d "$install_directory" ]; then
        echo "Installation path must be a directory, not a file or symlink: $install_directory" >&2
        exit 1
    fi
fi

mkdir -p "$HOME/.local/lib" "$HOME/.local/bin"
staging_directory=$(mktemp -d "$HOME/.local/lib/.agentbox-install.XXXXXX")

# Restore the previous installation if replacing its directory fails.
cleanup() {
    result=$?
    trap - 0
    if [ -d "$staging_directory/previous" ] && [ ! -e "$install_directory" ]; then
        mv "$staging_directory/previous" "$install_directory" || {
            echo "Restore the previous installation from $staging_directory/previous" >&2
            exit 1
        }
    fi
    rm -rf "$staging_directory"
    exit "$result"
}
trap cleanup 0
trap 'exit 130' INT
trap 'exit 143' TERM

# Copy completely before replacing the old tree. Removed modules stay removed.
mkdir "$staging_directory/application"
cp -R "$build_directory/." "$staging_directory/application/"
if [ -d "$install_directory" ]; then
    mv "$install_directory" "$staging_directory/previous"
fi
mv "$staging_directory/application" "$install_directory"
if [ ! -L "$command_path" ]; then
    ln -s "$install_directory/agentbox" "$command_path"
fi
echo "Installed $command_path"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo 'Add to your shell profile: export PATH="$HOME/.local/bin:$PATH"' ;;
esac
