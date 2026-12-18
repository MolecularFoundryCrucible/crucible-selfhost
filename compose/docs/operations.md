# Operations

Part of the [Docker Compose installation guide](../README.md). Commands run in `compose`.

## Secrets

Secrets are files in `secrets/`, provided to the containers as Docker Compose secrets (mounted at `/run/secrets/`, never placed in environment variables).

| File | Purpose |
|---|---|
| `POSTGRES_PASSWORD` | PostgreSQL administrator account: creates the database on first start, and is used for backups and the database health check. The API never uses it |
| `PGDB_PW` | The unprivileged `crucible` database account used by the API |
| `CRUCIBLE_SECRET_KEY` | Signs list cursors and the short-lived cookies and codes of the sign-in pages. Changing it interrupts sign-ins in progress, not existing sessions |
| `CRUCIBLE_AUTH_PEPPER` | Mixed into every password before it is stored, so that a copy of the database alone cannot be used to guess passwords. If it is lost, all passwords become unusable |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | Key pair the API uses with the file store, which it receives as `STORAGE_LOCAL_ACCESS_KEY_ID` and `STORAGE_LOCAL_SECRET_ACCESS_KEY`; SeaweedFS and `files-backup` use the same pair. With an external store, these files hold that store's key pair |

The directory is accessible only to its owner (`700`); the files are readable by all users (`644`) because the database container reads them as its own user.

Back up the secrets: a restored database requires the same `PGDB_PW`, `CRUCIBLE_SECRET_KEY` keeps existing sessions valid, and `CRUCIBLE_AUTH_PEPPER` keeps passwords valid. Store the copy of `CRUCIBLE_AUTH_PEPPER` in a different location from the database backups: the pepper protects stored passwords only while a copy of the database does not come with it.

### Other secret sources

Crucible reads each secret from exactly one of: a file named after it in the secrets directory (`/run/secrets` by default, or `CRUCIBLE_SECRETS_DIR`), a file named by `NAME_FILE`, or the `NAME` environment variable. Providing one secret through two sources stops the server with an error that names it. Any tool that writes secrets as files therefore works without changes:

- systemd: `LoadCredential=PGDB_PW:/etc/crucible/pgdb_pw` and `CRUCIBLE_SECRETS_DIR=%d`.
- Kubernetes: a Secret mounted as a volume at `/run/secrets`, or an external manager (Vault, AWS, Azure, Google) through the Secrets Store CSI Driver or the External Secrets Operator.
- Vault Agent or a similar sidecar: write each secret to a file and point `NAME_FILE` or `CRUCIBLE_SECRETS_DIR` at it.

## Backups

Back up the database, the stored files and the `secrets/` directory.

Warning: a database backup contains users' personal data, password hashes and API key hashes. Treat it like the secrets: encrypt it, and keep it in a private directory outside the repository.

Back up the database before the files: a file uploaded in between is then only an unreferenced extra, whereas the reverse order could leave a record referencing content missing from the backup.

The commands below encrypt the database backup with [age](https://age-encryption.org). Create a key pair once with `age-keygen -o ~/crucible-backup-key.txt`, store that file separately from the backups (a password manager, a second disk), and use the public key it prints (`age1...`) as the recipient.

```bash
mkdir -p ~/crucible-backups/files && chmod 700 ~/crucible-backups
(umask 077; docker compose exec -T db pg_dump --username postgres --dbname crucible --format custom | age --recipient age1yourpublickey > ~/crucible-backups/crucible-$(date +%F).dump.age)
docker compose run --rm --user "$(id -u):$(id -g)" files-backup
```

`files-backup` (rclone) copies both buckets through the S3 interface into `~/crucible-backups/files/`, or `CRUCIBLE_BACKUP_DIR/files/`, while the store is running, so uploads continue.

- Create the `files` directory first; otherwise Docker creates it owned by root and the copy cannot write to it.
- Each run copies only files not yet in the backup and never deletes from it. Stored files are never modified in place, so this incremental copy is a complete backup.
- The copy consists of plain files: `crucible-files/<dataset>/_files/<upload id>` for uploads (their names are in the database) and `crucible-records/<id>/record.json` for the metadata copies. Back up the directory further with standard tools (restic, rsync, a tape robot).
- With rootless Docker, omit `--user`.
- When Docker runs through `sudo`, the default directory is under root's home; set `CRUCIBLE_BACKUP_DIR` in `.env`.
- The same command backs up an external S3 store. It does not copy a Google Cloud Storage bucket (see [File storage](storage.md#google-cloud-storage)).

## Restore

Restoring into a running installation replaces its database and adds the backed-up files to the store. Stop `storage-cleanup` as well as `api`: while the database is partially restored, the cleanup could treat files as unreferenced and delete them.

```bash
docker compose stop api storage-cleanup
age --decrypt --identity ~/crucible-backup-key.txt ~/crucible-backups/crucible-2026-10-26.dump.age | docker compose exec -T db pg_restore --username postgres --dbname crucible --clean --if-exists
docker compose run --rm --user "$(id -u):$(id -g)" files-backup restore
docker compose up -d --wait
```

`up` runs the `migrate` step again, which upgrades a backup from an older version before the API starts. A backup from a newer version than the code cannot be restored; upgrade the code first.

To move to a new host, copy the repository, `.env`, `secrets/` and the backup; start the services once, then restore.

## Upgrading

```bash
(umask 077; docker compose exec -T db pg_dump --username postgres --dbname crucible --format custom | age --recipient age1yourpublickey > ~/crucible-backups/before-upgrade.dump.age)
git pull
docker compose pull
docker compose up -d --wait
```

The `migrate` step applies pending database migrations before the new API starts. If a migration fails, the database remains at the last completed migration, the API does not start, and `docker compose logs migrate` reports the cause; fix it and run the same command again, or restore the backup.

After each upgrade, compare `.env` with `.env.example` for new settings. Each API release lists what an operator must do under Upgrade notes in crucible-api's [CHANGELOG.md](https://github.com/MolecularFoundryCrucible/crucible-api/blob/main/CHANGELOG.md). After upgrading to API 4.3.1, run `docker compose exec api python -m app.cli db orphans`, which lists ingestion requests whose dataset or file was deleted, then the same command with `--commit`, which deletes them and validates the foreign keys that 4.3.1 adds. After upgrading to API 4.4.2 or later, run `docker compose exec api python -m app.cli datasets sizes`, which reports the datasets whose size differs from the total of their files, then the same command with `--commit`, which corrects them; sizes shown until then can be wrong. On a large installation, its first migration takes longer, because it builds an index on every file. An installation on an API older than 4.4.0 upgrades through 4.4.0 first ([below](#upgrading-from-an-api-older-than-440)), and one that last ran API 4.0 records the store on its files before that ([below](#recording-the-store-on-existing-files)). An installation created before 4.0.0 requires additional steps: see [Upgrading from 3.3.1 to 4.0.0](https://github.com/MolecularFoundryCrucible/crucible-api/blob/v4.5.0/docs/upgrading/3.3-to-4.0.md#docker-compose).

### Recording the store on existing files

API 4.1 records on every file the store that holds it, and later releases stop in `migrate` with `Rows without a store` while a file has none, before changing the database. The bundle names its store `local`. An installation that last ran API 4.0 records it with API 4.1.1 before it upgrades further: after `git pull`, instead of `docker compose up -d --wait`, run:

```bash
export CRUCIBLE_API_IMAGE=ghcr.io/molecularfoundrycrucible/crucible-api:4.1.1@sha256:57f0d84dfdf35a4a6aa10797fcb654ef49d82e81101c996bc5b46413cd8ef2e2
docker compose up -d --wait
docker compose exec api python -m app.cli files assign-store --store local
docker compose exec api python -m app.cli files assign-store --store local --commit
docker compose exec api python -m app.cli storage stores
```

The first `assign-store` counts the files without a store, the second records `local` on them, and `storage stores` then lists every file under `local` and exits 0. Then continue through API 4.4.0 ([below](#upgrading-from-an-api-older-than-440)). An installation on Google Cloud Storage first moves its settings from `CRUCIBLE_STORAGE_BACKEND=gcs` to `compose.override.yaml` ([File storage](storage.md#google-cloud-storage)). Background: crucible-api's [Moving from the single-store settings](https://github.com/MolecularFoundryCrucible/crucible-api/blob/v4.1.1/docs/uploads.md#moving-from-the-single-store-settings).

An installation that skipped this step with API 4.2.0 stopped after a migration that API 4.1.1 does not know, so 4.1.1 no longer starts on that database. Restore the backup taken before that upgrade into a new database (the stored files are unchanged), then run the commands above:

```bash
docker compose stop api storage-cleanup auth-cleanup
docker compose exec -T db dropdb --username postgres --force crucible
docker compose exec -T db createdb --username postgres --owner crucible crucible
age --decrypt --identity ~/crucible-backup-key.txt ~/crucible-backups/before-upgrade.dump.age | docker compose exec -T db pg_restore --username postgres --dbname crucible --exit-on-error
```

### Upgrading from an API older than 4.4.0

API 4.4.1 and later migrate only databases that API 4.4.0 has migrated; an older one stops in `migrate` with `upgrade it with release 4.4.0 first`, before changing the database. After `git pull`, instead of `docker compose up -d --wait`, run 4.4.0 once, then the current release:

```bash
export CRUCIBLE_API_IMAGE=ghcr.io/molecularfoundrycrucible/crucible-api:4.4.0@sha256:08886a75d3504ae9468ad0b1dfa2868a74bde6806d084232beca841d1e09dbcb
docker compose pull
docker compose up -d --wait
unset CRUCIBLE_API_IMAGE
docker compose up -d --wait
```

Follow [Upgrading to API 4.4.0](#upgrading-to-api-440) for what to do before and after it, and upgrade the Hub in the same window.

### Upgrading to API 4.4.0

API 4.4.0 and the Hub release that matches it are upgraded together ([Hub](hub.md)), because 4.4.0 changes how a person adds a sign-in method. Its migrations drop columns that earlier releases read. An installation that set `CRUCIBLE_AUTH_IDENTITY_LOOKUP=false` in `.env` first records its users' ORCID logins, before `git pull`, while the earlier API still runs:

```bash
docker compose exec api python -m app.cli identity backfill --issuer https://orcid.org
docker compose exec api python -m app.cli identity backfill --issuer https://orcid.org --commit
```

The first command only reports. After upgrading, remove `CRUCIBLE_AUTH_IDENTITY_LOOKUP` from `.env`; 4.4.0 ignores it. Background: crucible-api's [Upgrading from 4.3.2 to 4.4.0](https://github.com/MolecularFoundryCrucible/crucible-api/blob/v4.4.0/docs/upgrading/4.3-to-4.4.md).

### The API at /api/v4

The bundle serves the API at `/api/v4`; earlier versions served it at `/api/v3`, which now answers 308 to the same path under `/api/v4`, so existing clients keep working. An installation set up at `/api/v3` needs three changes after upgrading:

- If ORCID is used, register the new callback with ORCID: `https://<your address>/api/v4/oauth/callback/orcid`. Keep the old one registered until the upgrade is done.
- If the Hub is installed, set `HUB_AUTH_PUBLIC_API_URL` and `CRUCIBLE_API_BASE_URL` in the Hub's `.env` to the `/api/v4` address, and restart it.
- Point clients at `/api/v4` when convenient: `crucible config set api_url https://<your address>/api/v4`. nano-crucible 4.0.1 and later sign in through the redirect; 4.0.0 does not.

## Cleanup jobs

Two services run hourly and need no attention:

| Service | Command | Removes |
|---|---|---|
| `storage-cleanup` | `python -m app.cli storage cleanup` | Replaced file content past its retention period, and abandoned uploads (see [File storage](storage.md#file-versions-and-cleanup)) |
| `auth-cleanup` | `python -m app.cli auth cleanup` | Expired sign-in transactions, codes and Hub tokens, sign-in history older than one year (`CRUCIBLE_AUTH_EVENT_RETENTION_DAYS`), and accounts left pending approval for 30 days |

Either command accepts `--dry-run` to report what it would remove: `docker compose exec api python -m app.cli auth cleanup --dry-run`.

## Stopping and removing

`docker compose down` stops all services and keeps the data. With the Hub on the same host, stop the Hub project first: the shared `crucible` network cannot be removed while the Hub is attached.

Warning: `docker compose down -v` also deletes the database, the stored files (unless they are in a `CRUCIBLE_FILES_DIR` directory, which is kept) and the certificates; this cannot be undone.
