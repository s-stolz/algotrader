# Generate runtime environments from shared topology

Generate each process’s environment from shared topology, machine-local overrides, and local secrets so port changes reach Compose and its clients together and each container receives only the credentials it needs. Container memory reservations are soft because a hard cap could kill a backtest worker mid-Run even with spare memory in the Docker VM. The VM’s own memory limit still applies.
