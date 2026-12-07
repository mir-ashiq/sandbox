# Development MQTT broker

`dev/docker-compose.yml` starts [Eclipse Mosquitto](https://mosquitto.org) 2 with
the configuration in `dev/mosquitto/mosquitto.conf`:

| Port | Protocol | Used by |
|---|---|---|
| 1883 | MQTT over TCP | Python tools, ESP32 robot |
| 9001 | MQTT over WebSocket | browser tools |

```bash
docker compose -f dev/docker-compose.yml up -d
docker compose -f dev/docker-compose.yml logs -f mosquitto
docker compose -f dev/docker-compose.yml down
```

> [!CAUTION]
> **Development only.** This broker accepts anonymous clients without TLS: anyone
> who can reach its ports can publish commands to your objects. Keep it on your
> machine or on a trusted local network, and never forward its ports to the
> internet. A deployment with real objects needs authentication (password file
> or certificates) and access control lists.

Without Docker, any MQTT 3.1.1 or 5 broker works (for example `brew install
mosquitto` then `mosquitto -c dev/mosquitto/mosquitto.conf`).

To watch the traffic, with the Mosquitto clients installed:

```bash
mosquitto_sub -h localhost -t 'openmind/v1/#' -v
```

## Troubleshooting

The commands below were tried on Linux (Debian 13, Mosquitto 2.0.21), both
against the Docker broker and against a locally installed Mosquitto started
with `mosquitto -c dev/mosquitto/mosquitto.conf`.

### Port 1883 or 9001 is already in use

**Symptom.** The broker stops at once. `docker compose -f dev/docker-compose.yml
logs mosquitto` (or the output of a locally started Mosquitto) ends with:

```
Error: Address already in use
```

One busy port is enough: Mosquitto opens 1883 and 9001 in turn and fails on
the first conflict.

**Cause.** Something else already listens on the port: a broker from an
earlier `docker compose` run, a Mosquitto installed on the host (the Debian or
Ubuntu package starts a system service on 1883 at boot), or any other process.

**Fix.** Find the process that holds the port:

```bash
ss -ltnp | grep -E ':1883|:9001'    # Linux: the users:(...) column names it
lsof -nP -i :1883 -i :9001          # macOS
```

Stop it if it is a stale broker (`docker compose -f dev/docker-compose.yml
down`, or `kill <pid>` for a host Mosquitto; on a packaged Mosquitto,
`sudo systemctl stop mosquitto`). To run the development broker on other ports
instead, change the two `listener` lines in `dev/mosquitto/mosquitto.conf`,
for example to `18830` and `90010`, and in `dev/docker-compose.yml` change
only the host side of the two published ports (`"18830:1883"` and
`"90010:9001"`: the container still listens on 1883/9001). The Python tools
then need `--broker HOST:PORT` (or `--host`/`--port`, for example
`openmind-sandbox bridge --host localhost --port 18830`), and browser tools
the new WebSocket URL (below).

### Docker is not running, or `docker compose` is not found

**Symptom.** `docker compose -f dev/docker-compose.yml up -d` fails with
`docker: command not found`, with `Cannot connect to the Docker daemon at
unix:///var/run/docker.sock`, or with `docker: 'compose' is not a docker
command`.

**Cause.** Docker is not installed or the daemon is not running; on an older
installation only the standalone `docker-compose` (v1) exists, without the
`compose` subcommand.

**Fix.** Install Docker or start it (Docker Desktop, `sudo systemctl start
docker`), and give the broker time to pull `eclipse-mosquitto:2` on the first
run. With only the old command installed, `docker-compose -f
dev/docker-compose.yml up -d` starts the same file. Or skip Docker: any MQTT
3.1.1 or 5 broker works, as above (`brew install mosquitto`, or `apt install
mosquitto`, then `mosquitto -c dev/mosquitto/mosquitto.conf`). Beware that the
packaged service may already occupy 1883 (previous entry).

### How to check that the broker is up

**Symptom.** A Python tool exits with `BrokerUnavailableError: cannot reach
the MQTT broker ...` (it does not retry: start the broker first, then the
tool), or the traffic window stays empty.

**Cause.** The broker is not running, or not on the port the tool uses
(defaults `localhost:1883`).

**Fix.** Publish one message and read it back — with the Mosquitto clients
installed, two commands are enough:

```bash
mosquitto_sub -h localhost -t 'openmind/v1/#' -v -C 1 &
sleep 1
mosquitto_pub -h localhost -t 'openmind/v1/ping' -m 'ping'
```

The subscriber prints `openmind/v1/ping ping` and exits; with the broker down
both commands print `Error: Connection refused` instead. There is no
`openmind-sandbox` command that talks to the broker on its own, but
`uv run openmind-sandbox bridge` prints `Bridge: MQTT <host>:<port>` and
leaves its `mqtt_connected` state in the Connection panel of the cockpit, so
once the bridge is up it tells you whether the broker answers.

### The cockpit (or a browser tool) cannot connect over WebSocket

Two different WebSocket links exist; check which one fails.

The **Godot cockpit** connects to the **bridge**, not to the broker:
`ws://127.0.0.1:8780` by default ([cockpit.md](cockpit.md)).

**Symptom.** The Connection panel shows no bridge, or the cockpit reconnects
endlessly. **Cause.** `openmind-sandbox bridge` is not running, or it listens
on another port (`--ws-port`), so the cockpit's address does not match.
**Fix.** Start the broker and the bridge, then use the same address on both
sides — the scheme must be `ws://` (not `http://`):

```bash
godot --path godot -- --bridge=ws://127.0.0.1:8781
OPENMIND_BRIDGE_URL=ws://127.0.0.1:8781 godot --path godot
```

or **Settings → Bridge address…** in the running cockpit.

A **browser tool** connects to the **broker** instead, over the WebSocket
listener on port 9001; the URL form is `ws://localhost:9001` (the path does
not matter, `ws://localhost:9001/mqtt` answers the same handshake). If that
fails: port 1883 is plain MQTT, not WebSocket, so `ws://localhost:1883`
cannot work; and a page loaded over `https://` cannot open `ws://` (mixed
content), while the development broker offers no `wss://` — serve such tools
over `http://`.
