# WDS — Disaster recovery and facilitator operations

**Baseline:** WDS v3.35.3.0; startup launcher commit `8155d3e`  
**Validation date:** December 15, 2026  
**Scope:** Training only. Not an operational warning system.

## 1. Architecture and storage policy

- GitHub: application source, tests, configuration templates, and the current hosted case catalog and its published assets.
- Private AWS S3: prepared scenario backups and optional raw Level II radar backups.
- Private GitHub Codespace: facilitator dashboard, radar acquisition, preparation, restoration, and local playback.
- Cloudflare Coordinator: exercise timing; separate from scenario storage and delivery.

Use a **prepared-first** archive policy. Review and back up finished playable cases; retain raw radar in S3 only when useful for reprocessing or when reacquisition may be difficult. Keep original radar provenance with prepared assets. Do not include facilitator plans, trainee records, warning decisions, credentials, or unauthorized office information in scenario archives. Those materials, if retained, require their own approved storage and recovery process.

Keep the S3 bucket private, the facilitator port private, and prepared uploads disabled except for specifically reviewed cases. Do not use a full-access AWS profile for routine WDS storage operations.

## 2. Routine startup

From the WDS repository root:

```bash
bash START_WDS.sh
```

Verify port **8765** is forwarded with **Private** visibility in Codespaces. Open the forwarded URL at `/scenario_builder.html`. Confirm that the dashboard reports the backend online and AWS connected. Never make the facilitator port public.

If the AWS session has expired, renew the source profile, then retry:

```bash
aws login --profile default --remote
bash START_WDS.sh
```

For local playback without S3:

```bash
bash START_WDS.sh --offline
```

Stop the backend with Ctrl+C in its terminal. Use a second terminal for diagnostics and Git commands. The launcher disables prepared uploads by default. A normal Codespace stop is not the same as deletion: local files may survive a stop, but a deleted or rebuilt environment must not be treated as a backup.

## 3. Rebuild a lost Codespace

1. Create a new Codespace from the intended WDS repository and branch (`main` at this baseline). Verify the repository and expected commits. Do not assume unpushed changes can be recovered.
2. Recreate the Python environment using the tracked setup script. The verified environment used Python 3.14.2; use a compatible interpreter if that version is unavailable and verify the dependencies and tests.
3. Restore AWS CLI authentication and the restricted role configuration as described below.
4. Recreate the local bucket configuration file and run the startup launcher. Keep port 8765 private.
5. Restore missing prepared cases from S3. Verify the restored files and actual playback before relying on the installation for an exercise.

```bash
git status --short
git log -1 --oneline
bash SETUP_PREP_CODESPACES.sh
.venv-wds/bin/python -c 'import numpy, pyart, netCDF4, shapely; print("PASS: required dependencies imported")'
aws --version
```

The setup script requires a Codespace. If AWS CLI is absent, install a supported AWS CLI v2 release with `aws login` support using the official AWS instructions; this guide does not include an installer for it. Do not copy expired temporary credentials from an old environment.

## 4. Recreate AWS configuration

An authorized AWS operator must have access to the existing account and permission to assume the existing `WDS-S3-Storage` IAM role. This guide assumes that role, its trust policy, and the private S3 bucket still exist; it does not recreate IAM resources or recover a lost AWS account.

Known configuration:

| Setting | Value |
| --- | --- |
| Region | `us-east-2` (Ohio) |
| Source profile | `default` |
| WDS storage profile | `wds-s3` |
| IAM role name | `WDS-S3-Storage` |
| Bucket name prefix | `wds-training-archive-` |

Obtain the exact role ARN from IAM and exact bucket name from S3 in the authorized AWS console. Keep these account-specific values in local or separately approved configuration, not in the public-facing repository. Never commit access keys, session tokens, login authorization codes, or AWS credential files.

On a **fresh** environment, authenticate the source profile and configure the existing role (replace the example placeholders with the verified values):

```bash
aws login --profile default --remote
aws configure set region us-east-2 --profile default
aws configure set role_arn 'REPLACE_WITH_VERIFIED_ROLE_ARN' --profile wds-s3
aws configure set source_profile default --profile wds-s3
aws configure set region us-east-2 --profile wds-s3
```

At the login region prompt use `us-east-2`. Do not run `aws login` directly against the existing assume-role profile `wds-s3`. For an existing environment, inspect its profile configuration before changing anything.

Recreate the local launcher configuration:

```bash
mkdir -p "$HOME/.config/wds"
printf '%s\n' 'REPLACE_WITH_VERIFIED_BUCKET_NAME' > "$HOME/.config/wds/s3_bucket"
chmod 600 "$HOME/.config/wds/s3_bucket"
```

Validate restricted access (read-only):

```bash
aws sts get-caller-identity --profile wds-s3 --no-cli-pager >/dev/null
aws s3api head-bucket \
  --bucket "$(cat "$HOME/.config/wds/s3_bucket")" \
  --profile wds-s3 --region us-east-2 --no-cli-pager
```

If authentication fails, renew `default`. If role assumption or bucket access fails after renewal, inspect the existing authorization and resource configuration with an authorized administrator; do not broaden IAM permissions as a workaround. A successful bucket check does not itself verify object upload or restoration permissions.

## 5. Restore and verify a prepared scenario

In the facilitator dashboard, open **AWS storage** or the unified **Scenario library**, locate the recoverable S3 prepared case, and use its restore action. A completed backup has a ZIP archive and a completion manifest under `prepared/<case-id>/`. Restoration verifies archive and individual file SHA-256 digests and stages the data before publishing it locally.

Restoration refuses to overwrite an existing scenario. The currently published GitHub Pages case may already be present in a fresh Git checkout; do not delete it just to test restoration. Use a separate destination for testing, as below.

For a read-only integrity comparison of an existing local case against its S3 manifest and a genuine isolated restoration (run from the repository root; change `CASE_ID` to the desired approved backup):

```bash
export WDS_S3_BUCKET="$(cat "$HOME/.config/wds/s3_bucket")"
.venv-wds/bin/python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
import scenario_prepared_s3 as storage

CASE_ID = 'REPLACE_WITH_PREPARED_CASE_ID'
local = Path('web_data/scenarios')
remote = storage._manifest(storage.configuration(), CASE_ID)
storage._check(remote, CASE_ID)
with TemporaryDirectory(prefix='wds-recovery-') as tmp:
    root = Path(tmp)
    storage.restore(root, CASE_ID)
    _, _, files, size = storage._inventory(root, CASE_ID)
    if files != remote['files']:
        raise RuntimeError('Restored inventory differs from remote manifest')
    if (local / CASE_ID).exists():
        _, _, originals, original_size = storage._inventory(local, CASE_ID)
        if originals != files or original_size != size:
            raise RuntimeError('Restored files differ from local originals')
    print(f'PASS: {len(files)} files, {size / 1024**2:.2f} MiB verified')
PY
```

The temporary test copy is removed on completion; existing local cases and S3 objects are not modified. This check does not replace actual playback testing.

For functional recovery validation, use a separate application tree with the target case and raw caches excluded from the initial Git archive. Restore the case into that tree, stop the primary backend, and start the isolated backend on private port 8765 with `WDS_S3_BUCKET` and `WDS_S3_PREPARED_UPLOAD_IDS` unset. Use the original virtual environment's Python if appropriate. The current frontend expects port 8765 in Codespaces. Confirm that the case opens, radar products/elevations and timeline work, relocated geography and storm reports load, and warning drawing behaves normally. Use a standalone training session, not an active coordinated exercise. Stop the isolated backend before restarting the primary one.

## 6. Save new prepared cases

1. Prepare and validate the case in the private facilitator dashboard.
2. Review the actual JSON contents and generated assets for authorized storage. Filename validation and checksums are not content approval.
3. Stop the normal backend. In its terminal, authorize only the reviewed case ID and start the lower-level launcher:

```bash
export WDS_S3_BUCKET="$(cat "$HOME/.config/wds/s3_bucket")"
export WDS_S3_PREPARED_UPLOAD_IDS='REPLACE_WITH_APPROVED_PREPARED_CASE_ID'
bash RUN_PREP_CODESPACES.sh
```

4. In the dashboard, use **Save prepared case to S3** for that case. Confirm the completed archive is listed and verify restoration using section 5.
5. Stop the backend, unset the allowlist, and return to normal startup:

```bash
unset WDS_S3_PREPARED_UPLOAD_IDS
bash START_WDS.sh
```

The normal startup script clears upload approval; use the lower-level launcher only for deliberately approved uploads. The storage integration rejects unexpected files and symlinks, checks inventories, publishes its completion manifest last, and refuses differing completed backups. No routine S3 deletion is part of this workflow.

## 7. Facilitator Level II radar export

Use **Download Level II** on a prepared case in the private facilitator dashboard. The export uses local cached native data, an existing raw S3 backup, or the approved public archive as available. It packages the native radar volumes into a ZIP for download to the facilitator's computer; extract the files for use in a compatible radar viewer such as GR2Analyst.

For a transposed scenario, these are the **original source radar observations at the original site and times**, not relocated WDS radar products. Legacy cases may require timestamp matching; the exporter rejects ambiguous or missing matches rather than guessing. Public archive availability is not guaranteed. Future prepared cases record original scan provenance to improve matching. Export does not automatically create a new S3 backup.

## 8. Regression tests

Run from the repository root after setup or changes:

```bash
git diff --check
.venv-wds/bin/python TEST_BACKEND.py
.venv-wds/bin/python TEST_S3_STORAGE.py
.venv-wds/bin/python TEST_PREPARED_S3.py
.venv-wds/bin/python TEST_RADAR_EXPORT.py
```

Baseline: 6 + 7 + 9 + 6 = 28 passing Python tests. Investigate skipped core tests (including missing NumPy), not just failures. Browser regression coverage also exists in `TEST_PREPARED_BROWSER.py`; consult that script for its dependencies before running it. Test live exports, storage status and playback separately after UI or backend changes. Mocked S3/public archive tests do not establish live service availability.

## 9. Verified recovery baseline

On December 15, 2026, two prepared cases were uploaded to private S3, restored into isolated destinations, and compared with local originals. All 2,742 prepared files matched SHA-256 checksums (228.26 MiB total). The larger transposed case was also restored into an isolated application and its playback was reported to behave as expected with no original raw cache and S3 configuration disabled.

| Case | Prepared files | Size | Isolated restore |
| --- | ---: | ---: | ---: |
| Smaller, native radar | 516 | 40.96 MiB | 4.65 s |
| Larger, transposed radar | 2,226 | 187.30 MiB | 7.05 s |

The smaller case's raw backup was also restored and five files (four scans and manifest) matched originals in 12.21 seconds. Both local-cache and on-demand public archive Level II exports were reported successful. These timings are observations from one Codespace, not performance guarantees. A complete new-Codespace rebuild, live startup output for `START_WDS.sh`, and explicit GR2Analyst playback confirmation are not recorded in this baseline.

## 10. Hosted simulator and outstanding dependencies

**Do not untrack the current published prepared scenario yet.** `index.html` reads `cases.json`, and `geo_viewer.html` loads scenario assets relative to `web_data/scenarios/<case-id>/`. At this baseline one prepared case (2,226 files) is tracked in Git and used by the hosted simulator. `.gitignore` already excludes new generated scenario directories and raw/reference caches, but does not affect previously tracked files.

Private S3 backups do not replace the trainee-facing delivery mechanism and do not revoke access to any existing published copy. Before untracking published assets, implement and validate controlled scenario delivery to trainees, including authorized case selection, access expiration/revocation, and playback with no facilitator Codespace running. Keep the bucket private and preserve the existing hosted workflow until the replacement is tested. Do not rewrite Git history as routine cleanup.

Cloudflare Coordinator resources and configuration are separate; this recovery test did not prove a complete Cloudflare redeployment or coordinated multi-user exercise. Keep an approved separate recovery record for coordinator deployment, bindings, secrets and access controls. Preserve facilitator plans separately as appropriate; prepared archives deliberately exclude the library plan. A full infrastructure recovery depends on the continued availability of GitHub, AWS resources and authorized access, and any required coordinator configuration.

## 11. Maintenance checklist

- Keep application commits pushed and check `git status` before ending development sessions.
- Review prepared cases before backing them up; verify recovery and playback before relying on them.
- Keep raw backups optional; do not delete original data simply to test a backup.
- Maintain private port forwarding and restricted AWS permissions.
- Keep AWS identifiers and secrets out of public documentation and commits.
- Retest recovery after significant storage, converter, viewer, or deployment changes.
- Keep this guide updated as trainee delivery and coordinator recovery procedures evolve.

## Automated Codespaces startup (v3.35.4)

Implemented and validated December 15, 2026.
Implementation commit: `a4a26af`.

### Routine startup

1. Open the existing WDS Codespace.
2. Allow the automatic VS Code task to launch the backend.
3. Open the bookmarked private facilitator dashboard URL.

No manual terminal commands are required during normal startup.

### Automation safeguards

- Verifies that port 8765 is private before launching.
- Prevents duplicate automated backend processes.
- Checks AWS authentication and S3 bucket access.
- Falls back to offline mode when AWS is unavailable.
- Disables prepared scenario uploads by default.
- Reuses the existing Python environment.
- Does not automatically install dependencies or change port visibility.

### Recovery and troubleshooting

If port verification fails, manually forward port 8765
in the Ports panel and confirm Private visibility.

If automatic startup is disabled, use the VS Code command
palette and select Tasks: Manage Automatic Tasks.

If AWS credentials expire, renew them using:

    aws login --profile default --remote

Then terminate and rerun the WDS startup task to restore
S3 connectivity.

Manual startup alternatives:

    bash AUTO_START_WDS.sh
    bash START_WDS.sh
    bash START_WDS.sh --offline

Stop an existing backend before launching another.

A newly created Codespace requires initial Python setup,
AWS configuration, private port forwarding, and automatic
task approval.

### Verified tests

- Authenticated startup
- Private port verification
- Duplicate process prevention
- AWS offline fallback
- Automatic startup after workspace reload
- Automatic startup after full Codespace stop and restart
- Facilitator dashboard accessibility

No additional paid cloud computing services were introduced.
