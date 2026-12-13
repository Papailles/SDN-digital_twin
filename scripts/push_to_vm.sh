#!/usr/bin/env bash
# Run this on the HOST (not in the VM): make the VM's ~/sdn-digital-twin an exact
# copy of this project. Files deleted on the host are deleted in the VM too.
#
#   ./scripts/push_to_vm.sh                 # ComNetsEmu checkout in ~/comnetsemu
#   COMNETSEMU=/path/to/comnetsemu ./scripts/push_to_vm.sh
#
# Running processes in the VM keep the old code until you restart them
# (./scripts/start_all.sh).
COMNETSEMU=${COMNETSEMU:-$HOME/comnetsemu}
PROJECT=$(cd "$(dirname "$0")/.." && pwd)

[ -f "$COMNETSEMU/Vagrantfile" ] || { echo "No Vagrantfile in $COMNETSEMU (set COMNETSEMU=...)"; exit 1; }
cd "$COMNETSEMU" || exit 1

# 1. send the project as a tar stream into a staging folder in the VM
# 2. remove Python caches (some are root-owned, created by `sudo` runs)
# 3. rsync --delete: copy changes and delete what no longer exists on the host
tar -C "$(dirname "$PROJECT")" --exclude=__pycache__ -czf - "$(basename "$PROJECT")" \
  | vagrant ssh -c 'set -e
      rm -rf /tmp/sdt-push && mkdir -p /tmp/sdt-push ~/sdn-digital-twin
      tar -xzf - -C /tmp/sdt-push --strip-components=1
      sudo find ~/sdn-digital-twin -name __pycache__ -prune -exec rm -rf {} +
      rsync -a --delete /tmp/sdt-push/ ~/sdn-digital-twin/
      rm -rf /tmp/sdt-push' \
  && echo "Synced $PROJECT -> VM:~/sdn-digital-twin"
