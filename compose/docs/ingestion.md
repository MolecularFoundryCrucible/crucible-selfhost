# Ingestion

Part of the [Docker Compose installation guide](../README.md).

Ingestion reads an uploaded file and records what it finds on the file's dataset: scientific metadata, keywords, a thumbnail, and for some instruments samples and child datasets. It is optional: without it, uploads and downloads work unchanged and ingestion requests are refused.

`compose.ingestion.yaml` adds four services:

- `rabbitmq`: the message queue the API sends ingestion requests to.
- `ingestion-worker`: the [crucible-worker](https://github.com/MolecularFoundryCrucible/crucible-worker) ingestion image, which takes one request at a time, reads the file directly from the store and writes the results through the API.
- `ingestion-worker-loopback`: holds the worker's network and passes requests for `localhost` at the HTTP port to the proxy, so the worker can follow upload and download links when the public URL is `localhost` (the default).
- `publish-pending`: every minute, sends requests that RabbitMQ did not accept when they were made, for example while it was restarting.

| | |
|---|---|
| Worker | `crucible-worker-ingestion` 0.8.4, with crucible-ingestion 0.3.12 |
| Message queue | RabbitMQ 4.4 |
| Memory | About 300 MB more, plus what the largest files need while they are read |

## 1. Create the secrets

In the bundle's directory (`crucible-selfhost/compose`):

```bash
for name in RABBITMQ_API_PASSWORD RABBITMQ_WORKER_PASSWORD INGESTION_WORKER_S3_SECRET_ACCESS_KEY; do
  openssl rand -hex 32 > "secrets/$name"
done
openssl rand -hex 16 > secrets/INGESTION_WORKER_S3_ACCESS_KEY_ID
chmod 644 secrets/*
```

The two RabbitMQ passwords are for the API and the worker. With the bundled store, the `INGESTION_WORKER_S3_` key is created in SeaweedFS for the worker and can only read the upload bucket. With an [external store](storage.md#external-s3-compatible-storage), put a key that the store's administrator issued for reading the upload bucket in these two files instead.

## 2. Create the worker's account

The worker signs in to the API as a service account with the administrator role. Only an administrator signed in through a browser may give that role, not an API key, so use the nano-crucible command line (4.0 or later, set up as in installation step 5) signed in as the first administrator, with the password set through the link from installation step 4:

```bash
crucible login                                  # over SSH, with the port forwarded: crucible login --paste
crucible sa create --username ingestion-worker
crucible sa set-role <the MFID it printed> admin
```

`crucible sa create` prints the account's API key once. Write it to `secrets/INGESTION_WORKER_API_KEY`, then run `chmod 644 secrets/INGESTION_WORKER_API_KEY`.

## 3. Start it

In `.env`, add `compose.ingestion.yaml` to `COMPOSE_FILE`, after `compose.yaml` and any other files already listed:

```bash
COMPOSE_FILE=compose.yaml:compose.ingestion.yaml
```

Then run `docker compose up -d --wait`. `curl http://localhost:8080/api/v4/ingestors` then lists the ingestors the worker offers.

## Requesting ingestion

Ingestion is requested for a file that is already uploaded, with nano-crucible or `POST /api/v4/files/{file_id}/ingest?status=requested`, optionally with `ingestion_class` set to one of the listed ingestors; without it, the worker picks one from the file. `GET /api/v4/ingestion_requests/{id}` shows the progress: `requested`, `started`, then `complete`, `not supported`, `file not found` or `failed`.

Requests of every size share one queue and run one at a time. A file is downloaded to the worker's volume while it is read, so the host needs free disk space for the largest file.

## Settings

In `.env`:

| Setting | Default | Meaning |
|---|---|---|
| `CRUCIBLE_INGESTION_TIMEOUT_MINUTES` | `240` | How long one file may take. RabbitMQ then closes the worker's connection and offers the request again |
| `CRUCIBLE_INGESTION_WORKER_IMAGE` | the tested release | The worker image, for example one built with additional ingestors |
| `CRUCIBLE_INGESTION_DEPLOYMENT` | `crucible-worker-ingestion` | The name the worker registers its ingestors under; unique among the workers of this API |

## Failed requests

A request the worker cannot process is marked `failed` and its message moves to the queue `crucible.ingestion.all.failed`. A message that stops the worker repeatedly is moved there after 50 attempts. To list the queues and their message counts:

```bash
docker compose exec rabbitmq rabbitmqctl list_queues name messages
```

The failed queue keeps the messages until they are deleted (`docker compose exec rabbitmq rabbitmqctl purge_queue crucible.ingestion.all.failed`). To run a failed request again, request ingestion of the file again.

## Upgrading

The worker and RabbitMQ are upgraded with the rest of the bundle ([Upgrading](operations.md#upgrading)). Before moving RabbitMQ to a new minor version (for example 4.4 to 4.5), enable its feature flags with the running version:

```bash
docker compose exec rabbitmq rabbitmqctl enable_feature_flag all
```

## Removing ingestion

1. In `.env`, remove `compose.ingestion.yaml` from `COMPOSE_FILE`.
2. Run `docker compose up -d --wait --remove-orphans`; the API then refuses new ingestion requests.
3. Remove the worker's registration: `docker compose exec api python -m app.cli workers forget crucible-worker-ingestion --commit` (or the name in `CRUCIBLE_INGESTION_DEPLOYMENT`). Requests still waiting fail.
4. Delete the queue's data with `docker volume rm crucible_rabbitmq-data crucible_rabbitmq-topology crucible_ingestion-work`.

Requests still waiting in the queue are not processed.
