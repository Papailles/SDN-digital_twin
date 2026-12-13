# SDN Digital Twin

Automatically generates a **Digital Twin** of an SDN network: a second, fully
emulated Mininet network with its own Ryu controller. The twin is kept in sync
with the Physical Twin at runtime.

Requires a running ComNetsEmu VM.

## 1. Copy the code on the VM

On the host, from the project folder:

```bash
./scripts/push_to_vm.sh
```

This makes `~/sdn-digital-twin` in the VM an exact copy of the project. If ComNetsEmu is not in `~/comnetsemu`, run `COMNETSEMU=/path/to/comnetsemu ./scripts/push_to_vm.sh` instead.

## 2. Start everything

In the VM:

```bash
cd ~/sdn-digital-twin && ./scripts/start_all.sh
```

This opens the tmux session `dt` with four panes:

| Pane | Content |
|---|---|
| top left | Ryu #1, controller of the Physical Twin |
| top right | Ryu #2, controller of the Digital Twin |
| bottom left | `physical>` prompt |
| bottom right | `twin>` prompt |

Click a pane to type in it.

Without the script, open four terminals in the VM, in `~/sdn-digital-twin`, and start
them in this order:

```bash
./scripts/run_ryu.sh pt        # T1: Ryu #1 for the Physical Twin (OF 6653, REST 8080)
./scripts/run_ryu.sh dt        # T2: Ryu #2 for the Digital Twin  (OF 6654, REST 8081)
sudo ./physical_net.py         # T3: Physical Twin -> "physical>" prompt
sudo ./dt_manager.py           # T4: generates and syncs the twin -> "twin>" prompt
```

**Dashboard:** open <http://localhost:8082> in the host's browser.

## 3. Run the demo

In a **second** terminal in the VM:

```bash
cd ~/sdn-digital-twin && ./scripts/demo.sh
```

Press Enter to advance each step. For an unattended run, use
`./scripts/demo.sh --auto 3`, which advances every 3 s.

## 4. Or try commands by hand

In the `physical>` pane:

```
physical> link s2 s3 down        # twin: SET_LINK_STATE
physical> link s2 s3 up
physical> addhost h5 s3          # twin: ADD_HOST (th5)
physical> addswitch s5
physical> addlink s4 s5          # twin: ADD_SWITCH + ADD_LINK
physical> dellink s4 s5          # twin: DEL_LINK
physical> delswitch s5           # twin: DEL_SWITCH
physical> udpflow h1 h3 5        # 5 Mbit/s UDP flow, replayed in the twin
physical> stopflows
```

In the `twin>` pane:

```
twin> twin                       # the twin and its mapping to the PT
twin> diff                       # what differs right now
twin> traffic                    # link load and host-pair traffic, PT vs DT
twin> history                    # last operations applied by the sync
twin> pause                      # what-if: the twin stops following the PT
twin> link ts2 ts3 down          #   change the twin only
twin> resume                     # the twin goes back to the PT
```

Both prompts also accept the standard Mininet commands (`pingall`, `iperf`, ...).

## 5. Stop everything

In the VM, from a terminal **outside** the `dt` session:

```bash
cd ~/sdn-digital-twin && ./scripts/stop_all.sh
```

The logs of the last run are kept in `/tmp/dt-last-run/`.
