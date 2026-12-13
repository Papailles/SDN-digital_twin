#!/usr/bin/env bash
# One Ryu controller, for the Physical Twin or for the Digital Twin:
#
#   ./scripts/run_ryu.sh pt     # Ryu #1: OpenFlow :6653, northbound REST :8080
#   ./scripts/run_ryu.sh dt     # Ryu #2: OpenFlow :6654, northbound REST :8081
#
# Same stock apps in both: topology + statistics REST APIs and a learning switch.
case $1 in
  pt) OF=6653; REST=8080 ;;
  dt) OF=6654; REST=8081 ;;
  *) echo "usage: $0 pt|dt"; exit 1 ;;
esac
exec ryu-manager --observe-links \
  --ofp-tcp-listen-port $OF --wsapi-port $REST \
  ryu.app.rest_topology ryu.app.ofctl_rest ryu.app.simple_switch_13
