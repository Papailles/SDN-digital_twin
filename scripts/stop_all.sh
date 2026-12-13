#!/usr/bin/env bash
# Stop everything started by start_all.sh and clean up (run inside the ComNetsEmu VM):
#   both Mininet networks, dt_manager, both Ryu controllers, leftover iperf
#   flows, the tmux session "dt", and Mininet's leftovers (mn -c).
#
#   ./scripts/stop_all.sh
#
# The logs of the run are kept in /tmp/dt-last-run/ (mn -c deletes /tmp/*.log).

if [ -n "$TMUX" ] && [ "$(tmux display-message -p '#S')" = dt ]; then
  echo "You are inside the 'dt' session, which this script closes."
  echo "Run it from another terminal (e.g. a second 'vagrant ssh')."
  exit 1
fi

step() { echo "· $*"; }

# 1. Gentle stop first: 'exit' in the physical> and twin> CLIs lets Mininet tear its
#    network down properly and the twin stop its traffic replays.
if tmux has-session -t dt 2>/dev/null; then
  step "asking the physical and twin CLIs to exit"
  for w in dt pt; do
    pane=$(tmux show-environment -t dt "DT_PANE_$w" 2>/dev/null | cut -d= -f2)
    [ -n "$pane" ] && tmux send-keys -t "$pane" "exit" Enter 2>/dev/null
  done
  sleep 6
  step "closing the tmux session 'dt'"
  tmux kill-session -t dt 2>/dev/null
fi

# 2. Whatever is still running (patterns in [] so pkill never matches this script)
step "stopping dt_manager, the physical network and both Ryu controllers"
sudo pkill -f "python3 ./[d]t_manager"
sudo pkill -f "python3 ./[p]hysical_net"
sudo pkill -f "bin/[r]yu-manager"
sleep 1

# 3. iperf left behind by udpflow or by the twin's traffic replay
if pgrep -f "[i]perf -(u|s)" >/dev/null; then
  step "stopping leftover iperf flows"
  sudo pkill -f "[i]perf -u"; sudo pkill -f "[i]perf -s -u"
fi

# 4. Keep the logs, then let Mininet remove its switches, links and namespaces
mkdir -p /tmp/dt-last-run
cp /tmp/ryu1.log /tmp/ryu2.log /tmp/dt.log /tmp/dt-last-run/ 2>/dev/null \
  && step "logs saved in /tmp/dt-last-run/"
step "cleaning Mininet (mn -c)"
sudo mn -c >/dev/null 2>&1

# 5. Report
left=$(pgrep -af "[r]yu-manager|python3 ./[d]t_manager|python3 ./[p]hysical_net|[i]perf -(u|s)")
bridges=$(sudo ovs-vsctl list-br 2>/dev/null | tr '\n' ' ')
if [ -z "$left" ] && [ -z "$bridges" ]; then
  echo "All stopped and clean."
else
  echo "Still present:"; [ -n "$left" ] && echo "$left"; [ -n "$bridges" ] && echo "OVS bridges: $bridges"
  exit 1
fi
