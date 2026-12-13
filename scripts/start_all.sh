#!/usr/bin/env bash
# Start the whole demo in the tmux session "dt" (run inside the ComNetsEmu VM).
#
#   ./scripts/start_all.sh      one window, 4 panes side by side
#
# Panes:  ┌──────────────────────┬──────────────────────┐
#         │ ryu1: PT controller  │ ryu2: DT controller  │
#         ├──────────────────────┼──────────────────────┤
#         │ pt: physical>        │ dt: twin>            │
#         └──────────────────────┴──────────────────────┘
# Mouse mode is on: click a pane to type in it, drag borders to resize, wheel to scroll.
# Detach: Ctrl-b d (or close the terminal); come back: tmux attach -t dt
# Works from a plain shell and from inside another tmux session.
cd "$(dirname "$0")/.." || exit 1

if [ -n "$TMUX" ] && [ "$(tmux display-message -p '#S')" = dt ]; then
  echo "You are inside the 'dt' session, which this script recreates."
  echo "Detach first (Ctrl-b d), or run it from another tmux window/session."
  exit 1
fi

# stop a previous run (patterns in [] so pkill never matches this script itself)
tmux kill-session -t dt 2>/dev/null
sudo pkill -f "python3 ./[d]t_manager"; sudo pkill -f "python3 ./[p]hysical_net"
sudo pkill -f "bin/[r]yu-manager"; sudo mn -c >/dev/null 2>&1

RYU1="./scripts/run_ryu.sh pt 2>&1 | tee /tmp/ryu1.log"
RYU2="./scripts/run_ryu.sh dt 2>&1 | tee /tmp/ryu2.log"
PT="sudo ./physical_net.py"
DT="sudo ./dt_manager.py --log-file /tmp/dt.log"

# demo.sh and stop_all.sh find the panes through these session variables
remember() { tmux set-environment -t dt "DT_PANE_$1" "$2"; tmux select-pane -t "$2" -T "$3"; }

tmux new-session -d -s dt -n twins -x "$(tput cols 2>/dev/null || echo 200)" \
     -y "$(tput lines 2>/dev/null || echo 50)" "$RYU1"
P1=$(tmux display-message -p -t dt:twins '#{pane_id}')
P2=$(tmux split-window -h -t "$P1" -P -F '#{pane_id}' "$RYU2")
sleep 3
P3=$(tmux split-window -v -t "$P1" -P -F '#{pane_id}' "$PT")
sleep 12                     # switches connect + hosts announced
P4=$(tmux split-window -v -t "$P2" -P -F '#{pane_id}' "$DT")
remember ryu1 "$P1" "ryu1 · physical controller :8080"
remember ryu2 "$P2" "ryu2 · twin controller :8081"
remember pt "$P3" "pt · physical>"
remember dt "$P4" "dt · twin>"
tmux set-option -t dt pane-border-status top
tmux set-option -t dt pane-border-format " #{pane_title} "
tmux select-pane -t "$P3"
tmux set-option -t dt mouse on                    # no need for Ctrl-b to move around
tmux set-window-option -t dt:twins remain-on-exit on  # keep a crashed pane's error visible
echo "Started. Dashboard: http://localhost:8082 (on the host)"

if [ -n "$TMUX" ]; then
  exec tmux switch-client -t dt      # already inside tmux: switch, don't nest
else
  exec tmux attach -t dt
fi
