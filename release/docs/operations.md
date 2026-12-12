# Manage an installation

For first-time setup, follow the [installation guide](../README.md).

## Directories and commands

The setup wizard suggests these directories:

| Platform | Directories |
| --- | --- |
| macOS | `~/Library/Application Support/AlgoTrader/{config,data,state}` |
| Windows | `%LOCALAPPDATA%\AlgoTrader\{config,data,state}` |
| Linux | `$XDG_CONFIG_HOME/algotrader`, `$XDG_DATA_HOME/algotrader`, `$XDG_STATE_HOME/algotrader`, with standard XDG fallbacks |

To choose another root, use `--directory /path/to/AlgoTrader` on macOS/Linux or
`-Directory C:\path\AlgoTrader` on Windows. Use the same override for subsequent
commands, including upgrades. Each directory
has an independent Compose project and named database/Redis volumes. Keep the
configuration and state directories private: they contain credentials and backups.

Use the same launcher to manage the installation.

```sh
bash ./algotrader.sh status
bash ./algotrader.sh stop
bash ./algotrader.sh start
bash ./algotrader.sh add-account
bash ./algotrader.sh reconnect
```

Keep running these commands from the folder where you extracted the launcher.
A v0.0.2 or newer launcher uses the currently installed version, even if the
launcher's folder name contains an older version number.

`stop` preserves volumes. Services resume when Docker restarts unless explicitly
stopped.

Use `add-account` from an updated launcher to enroll another account. Choose
demo or live, grant view-only or trading access in cTrader, and confirm the
account in the terminal. The original account stays the default. Adding an
account recreates the running broker service and briefly interrupts its feeds.

Use `reconnect` to change access for an existing account. Select the account ID
and authorize the same account and environment. All accounts share the cTrader
application, so setup only prompts for replacement application credentials on
single-account installations. With multiple accounts, the broker briefly
restarts to pause the selected account before authorization and again to
restore it on success. If authorization fails or you cancel, other accounts
remain available. Run `reconnect` and select the paused account to retry.
With a single account, finish `reconnect` before using `start`. The private
`broker.env` file is retained if setup cannot confirm token replacement.

The launcher runs a temporary installer container with access to the local Docker
socket so it can manage this installation. Application containers have no socket
access. Do not use the launcher with a remote Docker engine.

Advanced settings belong in `config/topology.local.yaml`; secrets belong in
`config/.env.secrets.local`. Generated `.env.shared` and service env files are
outputs, not editable inputs. The installer manages internal service names and
ports to match the release proxy; saved internal-port overrides do not change
those generated values. Resource/logging overrides remain supported.

## Development and release installations

A source checkout and a packaged installation use separate Compose projects,
networks, and database/Redis volumes. Their data is independent. Running both
uses additional Docker resources and creates separate broker connections.

New release installations suggest `http://localhost:8000`; setup asks for another
port if it is occupied. Existing installations keep their saved application port,
including `8088` from v0.0.1. Development uses `5173` for its frontend and separate
API ports. Only the release frontend is published to the host; its database and
backend services remain internal.

Authorization temporarily uses host port `8080`. If setup reports that it is
occupied, stop the process using it and retry. Older development configurations
may publish the realtime health endpoint on that port. Keep the registered
cTrader redirect `http://localhost:8080/redirect` unchanged.

## Upgrade

From your launcher folder, check for the latest stable release. On macOS or
Linux, run

```sh
bash ./algotrader.sh upgrade
```

On Windows, run

```powershell
powershell -ExecutionPolicy Bypass -File .\algotrader.ps1 upgrade
```

Use the same directory option you used for setup. The launcher shows the installed
and available versions. Confirm to download the release ZIP, verify its checksum,
and upgrade your installation. To include prereleases such as alpha builds in the
search, add `--prerelease` on macOS or Linux, or `-Prerelease` on Windows.

### One-time launcher update for v0.0.1

Download the newer installer ZIP from [GitHub Releases](https://github.com/s-stolz/algotrader/releases/latest).
Copy **all its extracted contents** into your original launcher folder, alongside
the old `algotrader.sh` and `algotrader.ps1`. Replace the existing bundle files
when prompted.

If the installed version is still v0.0.1, run
`bash ./algotrader.sh upgrade --from-bundle` from that folder, or
`powershell -ExecutionPolicy Bypass -File .\algotrader.ps1 upgrade -FromBundle`
on Windows. Include the same installation directory option you used for setup.

If you already upgraded from a different folder, you only need to copy those
bundle files back into your original launcher folder and run `status` there.
Use plain `upgrade` from that folder for future releases.

### What happens to my data?

The installer downloads images first, blocks new backtest submissions, and
refuses an upgrade while runs are queued, running, cancelling, or an execution
slot is held or faulted. Finish or cancel active runs before retrying.

After all application writers stop, it creates a validated PostgreSQL dump, a
stopped-Redis archive, and a configuration/old-release archive under
`state/backups/`. If backup fails, no migrations run. The installer then starts
the new database image, applies ledgered migrations, starts services, verifies the
broker account, and records the new version. Interrupted history requests resume.

A failed migration leaves application services stopped and records a recovery
marker. Do not remove the marker just to restart. Keep the backup and failed
volumes; follow its `RECOVERY.md`. Automatic rollback and PostgreSQL-major-version
upgrades are not supported. See [manual recovery](recovery.md) for restoring
into fresh storage.

## Private strategies

In the Backtest Workspace, open the info icon beside the strategy selector for
the host paths. Reference examples are installed under `data/releases/<version>/examples`.
Save your own single-file Python builders under `data/strategies`. When adapting
an example, change its strategy ID and display name. Click **Reload strategies**
to activate edits. The release leaves private files in place across upgrades.
The installation's `strategy-archive` directory retains accepted private source
versions used by queued and saved Runs.
