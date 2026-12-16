# Publish a completed run from the laptop

Use this procedure once the real queue has stopped writing. `OPS_PUBLISH=0` leaves its artifacts in the run directory. Use the laptop's configured Git credential helper for publication. Keep the complete archive on the laptop and let the existing publisher select the bounded artifacts for the results branch. [Queue README](../b200/README.md) · [Results publisher](../b200/publish_results.py)

## Package from the DGX web terminal

Replace the example below with the exact basename in `~/sweeps`. Check the terminal queue status and manifest before proceeding. Review the archive contents for credentials or other private material before copying or publishing. The publisher accepts eligible real results and applies separate per-file and aggregate limits for logs and other artifacts.

```bash
RUN='REPLACE_WITH_REAL_RUN_BASENAME'
SRC="$HOME/sweeps"
tail -n 20 "$SRC/$RUN/STATUS.md"
ls -lh "$SRC/$RUN/queue_manifest.json"
du -sh "$SRC/$RUN"
df -h "$SRC"
find "$SRC/$RUN" -type l -print
```

Proceed only with the finished run, adequate free space and an empty symlink listing. Keep the temporary bundle outside the run directory. Each command below can be pasted by itself. Stop if any command fails.

```bash
X=$(mktemp -d "$SRC/.handoff.XXXXXX")
cd "$SRC"
find "$RUN" -type f -print0 | sort -z | xargs -0 -r sha256sum > "$X/files.sha256"
tar -czf "$X/$RUN.tgz" "$RUN" -C "$X" files.sha256
cd "$X"
sha256sum "$RUN.tgz"
ls -lh "$RUN.tgz"
```

Save the SHA-256 printed here independently. If the terminal portal has a file-download feature, download this archive from the printed directory (`pwd`) and continue to checksum verification on the laptop. For a terminal with clipboard access only, use these short commands to print the archive one small piece at a time.

```bash
base64 -w 76 "$RUN.tgz" | split -d -a 6 -l 64 - part-
ls part-* | wc -l
cat part-000000
```

Save the part count. Repeat `cat part-000000` with the next part name until all parts are copied. Copy only the Base64 lines, excluding the prompt and command. In laptop PowerShell, create or enter a fresh transfer directory, then run the following after copying each part. Change the part name on each iteration.

```powershell
$part = 'part-000000'
$payload = (Get-Clipboard -Raw) -replace '\s',''
if ($payload -notmatch '^[A-Za-z0-9+/]+={0,2}$' -or $payload.Length % 4) { throw 'Invalid Base64 clipboard text' }
[IO.File]::WriteAllText((Join-Path (Get-Location) $part), $payload + "`n", [Text.Encoding]::ASCII)
```

In Git Bash on Windows or Bash on Linux, enter the transfer directory. Compare the part count with the DGX value before reassembling. The zero-padded filenames put the parts in order.

```bash
RUN='REPLACE_WITH_REAL_RUN_BASENAME'
ls part-* | wc -l
LC_ALL=C cat part-* | base64 -d > "$RUN.tgz"
```

## Verify locally and publish

Run from the fresh transfer directory. Paste the expected SHA-256 saved from the DGX and stop if any check fails. If the archive came through the portal download, start here. Confirm the archive listing contains the expected run directory and checksum manifest before extracting.

```bash
RUN='REPLACE_WITH_REAL_RUN_BASENAME'
EXPECTED='REPLACE_WITH_DGX_SHA256'
printf '%s  %s\n' "$EXPECTED" "$RUN.tgz" | sha256sum -c -
tar -tzf "$RUN.tgz"
tar -xzf "$RUN.tgz"
sha256sum -c files.sha256
OUT="$(pwd -P)/$RUN"
```

From the laptop clone, activate its existing project Python environment and verify that `origin` points to `github.com/Benzene071106/internship-`. Keep the original run basename. The publisher uses an isolated worktree for the results branch and reports oversized files as skipped. Review the publisher output for `publish failed` because the shell wrapper is best-effort. [Publisher entry point](../b200/publish_results.sh)

```bash
git remote get-url origin | grep -Eq '^(https://github\.com/|git@github\.com:)Benzene071106/internship-(\.git)?bash b200/publish_results.sh "$OUT"
git fetch --no-tags origin refs/heads/results
git ls-tree FETCH_HEAD -- "results/$RUN"
git show "FETCH_HEAD:results/$RUN/queue_manifest.json" | cmp - "$OUT/queue_manifest.json"
git log -1 --format='%h %s' FETCH_HEAD -- "results/$RUN"
```

The tree listing should contain the intended run, and `cmp` should exit successfully. Review skipped files against the verified local archive. If the publisher reports a rejected push, preserve the archive and the local results commit and check the laptop's configured authentication or branch history before retrying. Keep the source run and transfer files until the laptop copy and remote result are verified.

bash b200/publish_results.sh "$OUT"
git fetch --no-tags origin refs/heads/results
git ls-tree FETCH_HEAD -- "results/$RUN"
git show "FETCH_HEAD:results/$RUN/queue_manifest.json" | cmp - "$OUT/queue_manifest.json"
git log -1 --format='%h %s' FETCH_HEAD -- "results/$RUN"
```

The tree listing should contain the intended run, and `cmp` should exit successfully. Review skipped files against the verified local archive. If the publisher reports a rejected push, preserve the archive and the local results commit and check the laptop's configured authentication or branch history before retrying. Keep the source run and transfer files until the laptop copy and remote result are verified.
