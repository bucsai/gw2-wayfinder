#!/bin/sh
# Forced command of the deploy key: deploys the image tag sent as the SSH command.
set -eu

tag=${SSH_ORIGINAL_COMMAND:-latest}
if ! echo "$tag" | grep -Eqx 'latest|sha-[0-9a-f]{7,40}'; then
  echo "Unknown tag: $tag" >&2
  exit 2
fi

cd "$(dirname "$0")"
export WAYFINDER_TAG="$tag"
docker compose pull app
docker compose up -d --wait --wait-timeout 180 app
docker image prune -af --filter label=org.opencontainers.image.source=https://github.com/bucsai/gw2-wayfinder
echo "Deployed $tag"
