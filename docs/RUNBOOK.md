# Runbook

For the person who operates one haso-mcp server. It says what to do, in order, when something happens;
why the server behaves as it does is in `docs/ARCHITECTURE.md`, and every name quoted here (log events,
metrics, audit fields, settings) is defined in `docs/TELEMETRY.md` and `docs/CONTRACTS.md`. Paths are those
of the systemd install in section 1. Examples use the fictional house Elm Cottage and its `kitchen-node`.

Two things to keep in mind throughout:

- **Logs** are JSON lines on standard error, so under systemd they are in the journal:
  `journalctl -u haso-mcp -o cat | jq -cR 'fromjson? | select(.level == "error")'`.
- **The audit trail** is `audit.jsonl` (and the rotated `audit.1.jsonl`, `audit.2.jsonl`, ...) in `data_dir`.
  It is where attribution lives: Home Assistant sees every action of this server as one user.

## 1. Install as a service (`standalone` mode)

Untried in v0.1: the unit and these steps are checked by tests as text and have not been run on a machine.

```sh
# The service user: no login, no home directory.
sudo useradd --system --no-create-home --shell /usr/sbin/nologin haso-mcp

# The program, in its own virtual environment (run from a checkout of this repository).
sudo python3 -m venv /opt/haso-mcp
sudo /opt/haso-mcp/bin/pip install .

# Configuration: root-owned, readable by the service, writable by root only. Start from the examples.
sudo install -d -m 0750 -o root -g haso-mcp /etc/haso-mcp
sudo install -m 0640 -o root -g haso-mcp examples/policy.yaml examples/clients.yaml /etc/haso-mcp/
sudo install -m 0644 deploy/systemd/haso-mcp.env /etc/haso-mcp/

# The Home Assistant long-lived token: one line, readable by root only. Create it for a dedicated,
# NON-admin Home Assistant user; that is enough for everything except the operator tool `system_log`.
sudo install -m 0600 -o root -g root /dev/null /etc/haso-mcp/ha_token
sudoedit /etc/haso-mcp/ha_token

sudo install -m 0644 deploy/systemd/haso-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now haso-mcp
curl -s http://127.0.0.1:8765/healthz        # {"status":"ok"}: the process runs (liveness only)
```

Then edit `/etc/haso-mcp/haso-mcp.env` (the Home Assistant address), `clients.yaml` and `policy.yaml` for your
house. The example files describe Elm Cottage, and every key hash in them is a placeholder that
authenticates nobody: issue real keys as in section 4.

`supervisor` mode (a Home Assistant app) uses `deploy/addon/config.yaml`; read the comments at its top
first: v0.1 listens on loopback only, and no container image ships with it.

### Running a command with the service's settings

`lint`, `reach` and `policy-explain` need the same settings and the same token as the service. Never run them
as root against `/var/lib/haso-mcp`: one root-owned file there and the server can no longer write its audit
log, which switches actuation off (section 3). This shell function runs a command as the service user, with
the credential loaded the way the unit loads it and a throw-away data directory. `--wait` hands back the
command's own exit status, so `haso ... lint && ...` stops on a finding; `--pipe` lets the output be piped:

```sh
haso() {
  sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp -p PrivateTmp=yes \
    -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
    -p LoadCredential=ha_token:/etc/haso-mcp/ha_token \
    /bin/sh -c 'export HASO_MCP_MODE=standalone HASO_MCP_DATA_DIR=/tmp \
                HASO_MCP_HA_TOKEN_FILE="$CREDENTIALS_DIRECTORY/ha_token"; exec env "$@"' sh "$@"
}
haso /opt/haso-mcp/bin/haso-mcp lint         # exit 1: a reference does not resolve; 2: files or Home Assistant unreadable
                                             # a warning (a cover with no device class) never changes the exit code
haso /opt/haso-mcp/bin/haso-mcp reach        # everything each key can do with NO witness
```

**After every edit of `clients.yaml` or `policy.yaml`:** raise `serial`, run `lint`, run `reach` and read its
output line by line. That list is exactly what a stolen key can do on its own, so reviewing it is the
acceptance test of your configuration. `clients.yaml` is picked up within 5 seconds (`clients_reload_s`) or at
once with `sudo systemctl reload haso-mcp`; `policy.yaml` needs `sudo systemctl restart haso-mcp` in v0.1.
A restart reads BOTH files, so it needs no reload after it. (A reload that arrives while the server is still
starting ends that start, and the unit starts it again 5 seconds later.)

## 2. A node was stolen

A key alone is deliberately worth little: its own room plus a small named set, six entities at a time,
reversible services, numbers inside your clamps, and the routines you marked `key_alone: true` (any voice
key runs those, whatever its room). Anything wider needed a press of the confirm button, which the server
observes through Home Assistant and a key cannot fake. Revoke first, investigate afterwards.

If that client's `key_alone` said `areas: all`, "its own room" was the whole house (every area, or every
entity of its `domains`), still six at a time and still never a NEVER entity. Do not work that out from the
file: step 2 prints the list, and it is the FIRST thing to read once the key is revoked. Look for GROUP
lights in it: a group is one line and one target, and Home Assistant acts on all its members, whatever
their area, labels or NEVER pins (`docs/CONTRACTS.md` section 8 says how to keep a wide group out of reach).

**1. Delete the client's entry from `clients.yaml`.** Keep a copy of the file as it was; step 2 needs it.

```sh
sudo cp -p /etc/haso-mcp/clients.yaml /etc/haso-mcp/clients.before.yaml
sudoedit /etc/haso-mcp/clients.yaml          # delete the whole `- id: kitchen-node` entry; raise `serial`
sudo systemctl reload haso-mcp               # SIGHUP: at once. Without it: within 5 seconds.
journalctl -u haso-mcp -o cat --since -2min | jq -cR 'fromjson? | select(.event | startswith("keys."))'
```

You must see `keys.loaded` with the new `serial`, and the audit trail gains a `config` / `clients_loaded`
record. **`keys.load.failed` means the edit did not parse: the PREVIOUS file stays in force and the key still
works.** Fix the file and reload again. From the moment of the reload the key is answered 401, and a
confirmation that node was waiting for can no longer complete. Its later attempts are `auth` /
`unknown_key` audit records with no client id. If you would rather see them attributed, set
`suspended: true` on the entry instead: the key is answered 403, each attempt is an `auth` / `suspended`
record naming the client, and you delete the entry later.

**2. Read what the key could do alone.**

```sh
haso HASO_MCP_CLIENTS_FILE=/etc/haso-mcp/clients.before.yaml /opt/haso-mcp/bin/haso-mcp reach \
  | grep '^kitchen-node '
```

One line per (entity, service), with the clamp that bounds a number and the routine that reaches a script:
`kitchen-node light.kitchen_ceiling light.turn_on key_alone_area`. This is the upper bound of the harm
without a button press. If a line surprises you, the policy was too wide: fix it before step 4. A scope of
`areas: all` prints one line per entity it covers TODAY, in every room; an entity that has no area is not
among them.

**3. Read the audit trail for its client id.**

```sh
sudo sh -c 'cat /var/lib/haso-mcp/audit*.jsonl' | jq -cs 'map(select(.client_id == "kitchen-node"
  and (.kind | IN("decision", "execution", "challenge", "auth")))) | sort_by(.at) | .[]'
```

Start from when the node was last known to be in the right hands.

| `kind` | What it tells you |
|---|---|
| `decision` | What was asked for and what policy answered: `outcome`, `tier`, `reason`, `entity_ids`, and the words of the turn (`text`) when the call was handled or refused. Written BEFORE anything ran. |
| `execution` | What actually changed (`entity_ids`), what failed (`failed_ids`), which `services`. An execution with `tier: "witness"` names the button that confirmed it (`evidence_entity`): somebody in the house pressed it. |
| `challenge` | Confirmations that were `minted`, `consumed`, `declined` or `refused`. Many `minted` with no `consumed` is a key asking for things it could not confirm. |
| `auth` | Refused requests, coalesced to one record a minute with a `count`: `expired_key`, `suspended`, `wrong_mount` (the key was tried on the operator mount). |

A `decision` and an `execution` with no `tool_call` record is a client that hung up; the action ran anyway.

**4. Issue a new key** for the replacement node.

```sh
/opt/haso-mcp/bin/haso-mcp keygen            # prints the key ONCE, and the sha256 line for clients.yaml
```

Add the entry again with the new hash (the same `id` is fine: the audit trail then reads as one story),
raise `serial`, run `lint` and `reach`, reload. Give the key to the node over a channel you trust; it is
stored nowhere, so a lost key means another `keygen`. Never put the old hash back. If the confirm button
went missing with the node, remove that device from Home Assistant first: the entry's `witness` pins its
`unique_id`. Delete `clients.before.yaml` when you are done.

## 3. `audit.write.failed` fires

The server writes a `decision` record BEFORE it acts and refuses to act when it cannot. So this event,
with `kind: "decision"`, means **voice control is failing closed**: `act`, `run_routine` and
`handle_utterance` answer `unavailable / audit_unavailable` and nothing runs. With another `kind` the
action stood and only its record is missing. Reads keep working either way.

1. Look at the event's `error_type` (a class name, never a message) and at how often it happens:
   `haso_audit_write_failures_total` and `haso_audit_write_duration_seconds` on `/metrics`.
2. `OSError` / `PermissionError`: `sudo ls -la /var/lib/haso-mcp`. Every file must belong to `haso-mcp`
   (mode 0600). A root-owned `audit.jsonl` or `.audit.jsonl.lock` is what a command run as root leaves
   behind: `sudo chown haso-mcp:haso-mcp` it. Then `df -h /var/lib/haso-mcp`: the log rotates at
   `audit_max_mb` and keeps `audit_keep_files` old files (300 MB in all by default), so this server alone
   cannot fill a disk, but something else can.
3. `TimeoutError`: the write was given up after its bounded wait (2 seconds). The disk is slow or hung;
   the record may still land. Look at the machine (an SD card at the end of its life looks like this).
4. Nothing needs restarting: every record opens the file afresh, so the next call succeeds as soon as the
   disk does. Confirm with a `decision` record newer than the failure. The lock file
   `.audit.jsonl.lock` is empty and may be deleted only while the server is stopped.

## 4. A key is about to expire

`keys.expiring` (warning; `key_owner`, `days_left`) is logged after every load of `clients.yaml`, and once a
day, when a client's longest-lived key has 14 days or less; `haso_key_days_until_expiry{client_id}` is the
same number as a gauge (`+Inf` when nothing of the client can expire). An expired key is answered 401 and
leaves `auth` / `expired_key` audit records that name its owner.

Rotate without downtime; a client may hold two keys at once for exactly this:

1. `haso-mcp keygen`, and add the new `sha256` as a SECOND entry under the client's `keys`. Raise `serial`,
   reload, and check for `keys.loaded`.
2. Move the node to the new key and watch it say hello: `node.hello` in the log, or
   `haso_node_hellos_total{client_id="kitchen-node"}` rising.
3. Remove the old entry (or give it a `not_after` a few days ahead), raise `serial`, reload.

`not_after` is an ISO 8601 timestamp WITH a UTC offset, such as `"2027-01-01T00:00:00+00:00"`; only an
absent `not_after` means "never expires", and anything else refuses the whole file.

## 5. Giving a cover a device class

The NEVER list refuses garage doors, doors and gates for every client, and it fails closed: a cover with
NO device class is treated as one of them, because a missing attribute must not open a door. Such a blind
is answered `refused / never_tier` even for a client whose scopes include it, and `haso-mcp lint` lists it
as a warning ("treated as NEVER until you give it one").

1. In Home Assistant open the entity's settings and set **Show as** to what it is: blind, shade, curtain,
   awning, shutter or window. (`garage`, `door` and `gate` stay NEVER by design.)
2. No restart: the server mirrors the registry and resyncs by itself within seconds
   (`house.sync.finished`).
3. Check: `lint` no longer lists it, and

   ```sh
   haso /opt/haso-mcp/bin/haso-mcp policy-explain --client kitchen-node \
     --action '{"action": "open", "targets": {"entity_ids": ["cover.lounge_blind"]}}'
   ```

   shows tier `witness` where it showed `never` (name a client whose scopes include the cover, or the
   answer is `out_of_scope`). Covers always need a witness, so they never appear in `reach`.
   `policy-explain` evaluates only and cannot act.

## 6. Anything else

`docs/TELEMETRY.md` section 3 lists the events worth an alert and why; `docs/MAINTAINING.md` section 3 says
which log events, spans and metrics to read first for each symptom.
