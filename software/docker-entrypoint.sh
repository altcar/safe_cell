#!/bin/sh
# Load secrets from files (Docker secrets) into env vars at runtime:
#   FOO_FILE=/run/secrets/foo  ->  FOO=<file contents>
# The value never appears in `docker inspect` or the image.
set -eu
for v in MDP_TOKEN AI_API_KEY ANTHROPIC_API_KEY; do
  eval "f=\${${v}_FILE:-}"
  if [ -n "$f" ]; then
    [ -r "$f" ] || { echo "entrypoint: secret file for $v is not readable: $f" >&2; exit 1; }
    export "$v=$(cat "$f")"
  fi
done
exec "$@"
