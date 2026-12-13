#!/usr/bin/env bash
# Guided live demo. Run it inside the VM *after* scripts/start_all.sh:
#
#   ./scripts/demo.sh            # press Enter to advance each step
#   ./scripts/demo.sh --auto 3   # rehearsal: advance automatically every 3 s
#
# Each step sends commands to the "physical>" (pt) and "twin>" (dt) tmux
# panes and prints what happened, plus the twin's reaction from its log.
# Run it from a separate terminal (e.g. a second `vagrant ssh`), not inside "dt".
# Keep the dashboard (http://localhost:8082 on the host) open next to it.

AUTO=0
[ "$1" = "--auto" ] && AUTO=${2:-3}
LOG=/tmp/dt.log
SESSION=dt

B=$'\e[1m'; DIM=$'\e[2m'; CY=$'\e[36m'; GR=$'\e[32m'; YE=$'\e[33m'; RS=$'\e[0m'

tmux has-session -t $SESSION 2>/dev/null || { echo "Run ./scripts/start_all.sh first"; exit 1; }
[ -f $LOG ] || { echo "No $LOG: is dt_manager running?"; exit 1; }

# The physical> (pt) and twin> (dt) panes, recorded by start_all.sh
pane() { tmux show-environment -t $SESSION "DT_PANE_$1" 2>/dev/null | cut -d= -f2; }
for w in pt dt; do
  { [ -n "$(pane $w)" ] && tmux display-message -p -t "$(pane $w)" '#{pane_id}' >/dev/null 2>&1; } \
    || { echo "Cannot find the '$w' pane: restart with ./scripts/start_all.sh"; exit 1; }
done

step=0
title() {
  step=$((step + 1))
  echo; echo "${B}${CY}── Step $step · $1 ${RS}"
  [ -n "$2" ] && echo "${DIM}$2${RS}"
  MARK=$(wc -l < $LOG)
}
next() {
  if [ "$AUTO" -gt 0 ]; then sleep "$AUTO"
  else read -r -p "${DIM}[Enter] next step${RS} " _; fi
}
# send WINDOW "command" [wait seconds] [max output lines to show]
send() {
  local win=$1 cmd=$2 wait=${3:-2} lines=${4:-0}
  local label; [ "$win" = pt ] && label="physical>" || label="twin>"
  echo "${YE}${label}${RS} $cmd"
  tmux send-keys -t "$(pane $win)" "$cmd" Enter
  sleep "$wait"
  if [ "$lines" -gt 0 ]; then
    # Only the command's own output: everything after the last line that echoes
    # the command ("twin> cmd", or just "cmd" when a log line broke the prompt),
    # without blank lines, prompts and log lines.
    tmux capture-pane -p -J -S -300 -t "$(pane $win)" \
      | awk -v c="$cmd" '{ l = $0; sub(/[ \t]+$/, "", l); line[NR] = $0
                           if (l == c || substr(l, length(l) - length(c) - 1) == "> " c) last = NR }
                         END { for (i = last + 1; i <= NR; i++) print line[i] }' \
      | grep -v '^[[:space:]]*$' \
      | grep -vE '^(physical|twin)>|^[0-9:]{8} (INFO|WARN|ERROR)' \
      | head -n "$lines" | sed 's/[[:space:]]*$//; s/^/    /'
  fi
}
reaction() {   # what the twin did since the step started
  # A replay is restarted while the PT's moving average ramps up or down:
  # keep only the last line of each host pair.
  local new; new=$(tail -n +$((MARK + 1)) $LOG | grep -E "sync  |traffic:" \
    | awk '{ line[NR] = $0; key[NR] = NR
             if ($0 ~ /traffic:/) { match($0, /th[0-9]+->th[0-9]+/)
                                     pair = substr($0, RSTART, RLENGTH); key[NR] = pair; last[pair] = NR } }
           END { for (i = 1; i <= NR; i++) if (key[i] == i || last[key[i]] == i) print line[i] }' \
    | cut -c1-100)
  if [ -n "$new" ]; then echo "${GR}  twin log:${RS}"; echo "$new" | sed 's/^/    /'
  else echo "${DIM}  (no twin changes yet)${RS}"; fi
}

clear
echo "${B}SDN Digital Twin · live demo${RS}"
echo "Physical Twin (Mininet + Ryu :8080)  →  Digital Twin (Mininet + Ryu :8081)"
echo "Dashboard: http://localhost:8082"
next

title "Automatic generation" \
  "dt_manager read the PT through the Ryu REST API and built the twin by itself."
grep -E "generated in|ADD_" $LOG | head -14 | cut -c1-100 | sed 's/^/    /'
next

title "Same behaviour in both twins" "pingall gives the same reachability matrix."
send pt "pingall" 6 6
send dt "pingall" 6 6
next

title "Link failure in the PT" "The twin reads Ryu every 0.5 s and follows within half a second."
send pt "link s2 s3 down" 2
reaction
send dt "th1 ping -c1 -W1 th3" 2 6
next

title "Link repaired"
send pt "link s2 s3 up" 3
reaction
next

title "A new host joins the PT"
send pt "addhost h5 s3" 4 1
reaction
next

title "Traffic: measured in the PT, replayed in the DT"
send pt "udpflow h1 h3 5 600" 1 1
send pt "udpflow h2 h4 2 600" 9 1
reaction
send dt "traffic" 2 12
next

title "What-if: fail a link in the twin only, under real load" \
  "On the dashboard: Pause, then click ts2–ts3. Here the same thing from the CLI."
send dt "pause" 1 1
send dt "link ts2 ts3 down" 1
send dt "diff" 2 4
send dt "th1 ping -c1 -W1 th3" 2 6
echo "${DIM}  The PT is untouched:${RS}"
send pt "h1 ping -c1 -W1 h3" 2 6
next

title "Resume: the twin goes back to the PT"
send dt "resume" 3 1
reaction
send dt "diff" 2 4
next

title "Clean up"
send pt "stopflows" 1 1
send pt "delhost h5" 3 1
reaction
echo; echo "${B}Demo finished.${RS}"
