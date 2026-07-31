#!/usr/bin/env bash
# Twice-daily backup of reminders agent CHANGING DATA to the /r10 ZFS array.
#
# Backs up user-layer files and generated output. Does NOT back up .git or
# __pycache__ — code is versioned on GitHub and pycache is ephemeral.
#
# Skips entirely when the data is unchanged since the last backup (content hash),
# so identical archives never pile up. Keeps the most recent $KEEP archives.
set -euo pipefail

SRC="/home/alex/reminders"
DEST="/r10/reminders-backups"
KEEP=14
LOG="$DEST/backup.log"
HASHFILE="$DEST/.last-content-hash"

mkdir -p "$DEST"
log() { echo "[$(date '+%F %T %Z')] $*" >> "$LOG"; }

# Only the paths that actually change — scripts, data, results, images, config.
# Excludes .git, __pycache__, and *.bak.
PATHS=( agent.py notify.py run.sh requirements.txt CLAUDE.md
        sites.md results.md agent.log
        jea-summer-camp-crop.PNG swim-june-2026-aquatic-center.PNG
        .notify_seen.json )

cd "$SRC"
EXIST=()
for p in "${PATHS[@]}"; do [ -e "$p" ] && EXIST+=("$p"); done
[ ${#EXIST[@]} -gt 0 ] || { log "FAIL no data paths found under $SRC"; exit 1; }

# Content hash over file contents (excluding *.bak), independent of mtimes.
HASH="$(find "${EXIST[@]}" -type f ! -name '*.bak' -print0 2>/dev/null \
        | sort -z | xargs -0 sha256sum 2>/dev/null | sha256sum | cut -d' ' -f1)"

if [ -f "$HASHFILE" ] && [ "$HASH" = "$(cat "$HASHFILE")" ]; then
  log "SKIP no data change since last backup"
  exit 0
fi

TS="$(date +%Y%m%d-%H%M)"
ARCHIVE="$DEST/reminders-data-$TS.tar.gz"
if tar -czf "$ARCHIVE.tmp" -C "$SRC" --exclude='*.bak' "${EXIST[@]}" 2>>"$LOG" \
   && tar -tzf "$ARCHIVE.tmp" >/dev/null 2>>"$LOG"; then
  mv "$ARCHIVE.tmp" "$ARCHIVE"
  echo "$HASH" > "$HASHFILE"
  log "OK $(du -h "$ARCHIVE" | cut -f1) $ARCHIVE"
else
  rm -f "$ARCHIVE.tmp"; log "FAIL tar/verify — discarded, prior backups kept"; exit 1
fi

# Retention: keep newest $KEEP, prune older. Only after a verified backup.
ls -1t "$DEST"/reminders-data-*.tar.gz 2>/dev/null | tail -n +$((KEEP+1)) | while read -r old; do
  rm -f "$old" && log "pruned $old"
done
log "DONE"
