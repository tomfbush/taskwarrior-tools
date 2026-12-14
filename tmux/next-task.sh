#!/bin/bash
# Shared helper: outputs JSON for the next pending task with a due date.
# Respects elapsed wait dates. Outputs nothing if no task qualifies.
#
# Output: {"id":63,"project":"UB","due_epoch":1234567890,"due_time":"11:00","desc":"..."}
#
# Consumers:
#   tmux/tmux-next-task  — formats for tmux status bar
#   precmd() in ~/.zshrc — formats for shell prompt

TASK_BIN=/opt/homebrew/bin/task
JQ_BIN=/usr/bin/jq

NOW_UTC=$(date -u +%Y%m%dT%H%M%SZ)

TASK=$($TASK_BIN rc.verbose=nothing rc.json.array=on rc.context= status:pending export 2>/dev/null | \
    $JQ_BIN -c --arg now "$NOW_UTC" \
    '[.[] | select(.due != null and (.wait == null or .wait <= $now))] | sort_by(.due) | .[0]' \
    2>/dev/null)

if [[ -z "$TASK" || "$TASK" == "null" ]]; then
    exit 0
fi

DUE=$($JQ_BIN -r '.due' <<< "$TASK")
DUE_EPOCH=$(date -j -u -f "%Y%m%dT%H%M%SZ" "$DUE" +%s 2>/dev/null)
DUE_TIME=$(date -r "$DUE_EPOCH" "+%H:%M" 2>/dev/null)

$JQ_BIN -c --argjson due_epoch "$DUE_EPOCH" --arg due_time "$DUE_TIME" \
    '{id: .id, project: (.project // ""), due_epoch: $due_epoch, due_time: $due_time, desc: .description}' \
    <<< "$TASK"
