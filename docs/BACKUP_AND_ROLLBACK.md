# Staging Backup & Rollback Guide

## 1. Overview & Safety Guarantees

`ward-asset-sentinel/scripts/backup_staging_mongo.py` provides deterministic, checksum-verified backup, offline integrity checking, and controlled rollback for `c2_16_wardsense_staging`.

Mandatory safeguards built into the tool:
1. Requires `WARD_ENV=staging` and strictly targets database **`c2_16_wardsense_staging`**. Any configuration resolving to `c2_16_wardsense`, `admin`, `local`, `config`, or non-staging environments raises `MongoConfigError` before connecting.
2. Stores BSON Extended JSON (preserving timezone-aware UTC `datetime` values and exact collection types) under gitignored `backups/<snapshot>/` alongside `schemas_snapshot.json` and SHA-256 `manifest.json`.
3. Never writes MongoDB URIs, usernames, or passwords into backup artifacts.
4. `restore` defaults to `--dry-run` (zero database writes) and requires explicit `--apply` to execute writes.

---

## 2. Commands

Run from `ward-asset-sentinel/`:

### Create a Staging Snapshot (`backup`)
```powershell
# Preview counts without writing files
python scripts/backup_staging_mongo.py backup --dry-run

# Export all 14 collections + SHA-256 manifest
python scripts/backup_staging_mongo.py backup --output-dir ..\backups\staging_pre_deploy
```

### Verify Backup Integrity Offline (`verify`)
Validates `manifest.json`, SHA-256 checksums for every collection file and `schemas_snapshot.json`, exact record counts, and strict `$jsonSchema` conformance against `ward/mongo.py`:
```powershell
python scripts/backup_staging_mongo.py verify ..\backups\staging_pre_deploy
```

### Controlled Rollback / Restore (`restore`)
```powershell
# Dry-run plan (default — no database writes)
python scripts/backup_staging_mongo.py restore ..\backups\staging_pre_deploy

# Idempotent non-destructive restore/upsert (counters preserved monotonically with $max)
python scripts/backup_staging_mongo.py restore ..\backups\staging_pre_deploy --apply

# Exact-snapshot rollback (also removes staging docs inserted after snapshot without dropping validators/indexes)
python scripts/backup_staging_mongo.py restore ..\backups\staging_pre_deploy --apply --prune-extras
```

---

## 3. Pre-Migration / Post-Failure Rollback Procedure

1. Before running any staging import or schema update, run `backup` (when `c2_16_wardsense_staging` contains records) and run `verify` on the created directory.
2. If an import or manual staging test leaves unintended documents or modified records:
   - Run `restore <backup_dir>` (dry-run) to inspect expected counts.
   - Run `restore <backup_dir> --apply --prune-extras` to revert collection contents cleanly while preserving all 14 `$jsonSchema` validators, all 57 indexes, and monotonic `counters` (`$max` prevents ID collisions with any logs created meanwhile).
3. On partial-unique-index collections (`work_orders`), `restore_staging_database()` writes inactive/historical work orders before active standard orders (`is_active_standard_order: true`) to prevent transient duplicate key errors.

---

## 4. Test Verification
Tested offline in `ward-asset-sentinel/tests/test_backup_restore.py`:
- Production database and wrong `WARD_ENV` rejection before connection.
- Full export (`manifest.json`, `schemas_snapshot.json`, UTC `datetime` BSON roundtrip) + zero secrets in output.
- Dry-run restore makes zero database writes.
- `--apply --prune-extras` removes post-snapshot additions while preserving `counters` monotonically (`>= 25`).
- Checksum tampering fails verification with `BackupError: SHA-256 mismatch`.
