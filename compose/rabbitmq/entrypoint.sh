#!/bin/sh
# Writes the deployment's definitions (00-bundle.json) from the secrets, adds the API's exchanges
# and the bundle's queue, and starts RabbitMQ, which imports them in name order.
set -eu
definitions=/tmp/definitions
mkdir -p "$definitions"
hash() { rabbitmqctl -q hash_password "$(cat "/run/secrets/$1")"; }
timeout_ms=$((${CONSUMER_TIMEOUT_MINUTES:?} * 60000))
cat > "$definitions/00-bundle.json" <<EOF
{"vhosts": [{"name": "/"}],
 "users": [
  {"name": "crucible-api", "password_hash": "$(hash RABBITMQ_API_PASSWORD)", "hashing_algorithm": "rabbit_password_hashing_sha256", "tags": []},
  {"name": "crucible-worker", "password_hash": "$(hash RABBITMQ_WORKER_PASSWORD)", "hashing_algorithm": "rabbit_password_hashing_sha256", "tags": []}],
 "permissions": [
  {"user": "crucible-api", "vhost": "/", "configure": "^$", "write": "^crucible[.](ingestion|postprocessing)$", "read": "^$"},
  {"user": "crucible-worker", "vhost": "/", "configure": "^$", "write": "^$", "read": "^crucible[.]ingestion[.]all$"}],
 "policies": [
  {"vhost": "/", "name": "crucible-ingestion", "pattern": "^crucible[.]ingestion[.]all$", "apply-to": "queues", "priority": 0,
   "definition": {"dead-letter-exchange": "crucible.ingestion.dlx", "dead-letter-strategy": "at-least-once",
                  "overflow": "reject-publish", "delivery-limit": 50, "consumer-timeout": $timeout_ms}}]}
EOF
cp /usr/share/crucible/rabbitmq/api/10-crucible-api.json /etc/rabbitmq/crucible/50-bundle-ingestion.json "$definitions/"
exec docker-entrypoint.sh rabbitmq-server
