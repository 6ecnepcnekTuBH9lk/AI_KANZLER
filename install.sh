#!/bin/sh
set -eu
umask 077
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
exec python3 -I "$root/scripts/deploy.py" install "$@"
