#!/bin/bash
# auto_backup.sh
# Automated git commit script for YOGA system

cd "$(dirname "$0")" || exit 1

GIT_BIN=$(command -v git)
LOG_FILE=".auto_backup.log"

if [ -z "$GIT_BIN" ]; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') ERROR: git command not found" >> "$LOG_FILE"
    exit 1
fi

# Add all changed files
$GIT_BIN add -A

# Check if there's anything to commit
if $GIT_BIN diff --cached --quiet; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') INFO: No changes to commit" >> "$LOG_FILE"
else
    # Commit changes
    $GIT_BIN commit -m "auto-backup: $(date '+%Y-%m-%d %H:%M:%S')"
    echo "$(date '+%Y-%m-%d %H:%M:%S') SUCCESS: Committed changes" >> "$LOG_FILE"
    
    # Optional: push to remote
    PUSH_REMOTE=0
    if [ $PUSH_REMOTE -eq 1 ]; then
        if $GIT_BIN push origin main >> "$LOG_FILE" 2>&1; then
            echo "$(date '+%Y-%m-%d %H:%M:%S') SUCCESS: Pushed to remote" >> "$LOG_FILE"
        else
            echo "$(date '+%Y-%m-%d %H:%M:%S') ERROR: Failed to push to remote" >> "$LOG_FILE"
        fi
    fi
fi
