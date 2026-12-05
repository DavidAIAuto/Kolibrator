#!/bin/sh
# Starts as root only long enough to give the app user the models directory (Fly.io
# volumes mount owned by root), then runs the command as the unprivileged app user.
set -e
if [ "$(id -u)" = "0" ]; then
  if [ -n "$FLY_APP_NAME" ]; then
    chown -R app:app /app/artifacts
  fi
  # HOME must follow the user: libraries look there (e.g. ~/.postgresql for TLS files).
  export HOME=/home/app
  exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"
