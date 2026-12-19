# Hosting the rBench rating tool on a VPS

Run the rating tool on a Linux server so raters can reach it at your own domain
over HTTPS, with the process supervised by **systemd** (auto-restart on crash or
reboot) and TLS handled by **Caddy**.

---

## Prerequisites

- A VPS running a recent Linux (examples use Ubuntu/Debian with `apt`).
- A domain name you control.
- SSH access with `sudo`.

## 1. Point your domain at the server

Create a DNS **A record** for your domain (e.g. `rbench.example.com`) pointing at
the VPS's public IP. Caddy needs this resolvable before it can obtain a
certificate. Verify with `dig +short rbench.example.com`.

## 2. Create a service user

Run the tool as a dedicated, unprivileged user. Its `--home` becomes the
workspace; `init-service` (step 4) creates `benchmark/{unrated,rated}` inside it.

```bash
sudo adduser --system --group --home /srv/rbench rbench
```

## 3. Install the tool in a virtual environment

With [uv](https://docs.astral.sh/uv/):

```bash
sudo -u rbench sh -c 'cd /srv/rbench && uv venv .venv && uv pip install --python .venv/bin/python rbench-rating-tool'
```

Or with plain pip:

```bash
sudo apt update && sudo apt install -y python3 python3-venv
sudo -u rbench python3 -m venv /srv/rbench/.venv
sudo -u rbench /srv/rbench/.venv/bin/pip install rbench-rating-tool
```

The `rbench` command is now at `/srv/rbench/.venv/bin/rbench`.

## 4. Generate the systemd + Caddy config

`init-service` writes `rbench.service` and `Caddyfile` into the `--workdir`. It
does not touch system locations; you install them in the next steps.

```bash
sudo -u rbench /srv/rbench/.venv/bin/rbench init-service \
    --domain rbench.example.com \
    --workdir /srv/rbench \
    --user rbench \
    --rbench-bin /srv/rbench/.venv/bin/rbench
```

Defaults: `--host 127.0.0.1`, `--port 5000`, `--output-dir` = `--workdir`,
`--benchmark-dir` = `<workdir>/benchmark`. The generated `rbench.service`:

```ini
[Unit]
Description=rBench rating tool
After=network.target

[Service]
Type=simple
User=rbench
WorkingDirectory=/srv/rbench
Environment=RBENCH_RATING_TOOL_BENCHMARK_DIR=/srv/rbench/benchmark
ExecStart=/srv/rbench/.venv/bin/rbench serve --host 127.0.0.1 --port 5000
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

## 5. Install and start the systemd service

```bash
sudo cp /srv/rbench/rbench.service /etc/systemd/system/rbench.service
sudo systemctl daemon-reload
sudo systemctl enable --now rbench
systemctl status rbench          # should be "active (running)"
journalctl -u rbench -f          # follow logs
```

## 6. Install Caddy and the reverse proxy

Install Caddy ([official instructions](https://caddyserver.com/docs/install)), then
use the generated Caddyfile:

```bash
sudo cp /srv/rbench/Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

```caddy
rbench.example.com {
    reverse_proxy 127.0.0.1:5000
}
```

If you already run other sites in Caddy, copy the block into your existing
`/etc/caddy/Caddyfile` instead of overwriting it. Caddy obtains and renews a
Let's Encrypt certificate on the first request.

## 7. Create accounts

`rbench serve` requires login. Create the `admin` account (it gets the admin
panel at `/admin`) and one account per rater:

```bash
sudo -u rbench /srv/rbench/.venv/bin/rbench users add admin
sudo -u rbench /srv/rbench/.venv/bin/rbench users add alice
```

Passwords are stored as scrypt hashes in `~rbench/.rbench_rating_tool/users.json`
(mode `600`; override the folder with `RBENCH_RATING_TOOL_DATA_DIR`). Accounts can
also be managed from the admin panel, or with
`rbench users list | passwd <name> | remove <name>`.

Every rater starts locked to the first (matching) pass. Switch a rater to the
second (rating) pass, or back, from the admin panel or with:

```bash
sudo -u rbench /srv/rbench/.venv/bin/rbench users second-pass alice
sudo -u rbench /srv/rbench/.venv/bin/rbench users first-pass alice
```

The second pass is kept in a separate rated file (`…-matched_second-pass.csv`
next to the first-pass file), pre-populated from the rater's first pass.

## 8. Verify

Browse to **`https://rbench.example.com/`**: you should get a valid certificate
and the login page.

---

## Sync benchmark data in and out

Raters work on recall files under `<benchmark-dir>/unrated/` and their results are
written to `<benchmark-dir>/rated/<username>/`. The expected input layout is

```
unrated/<datasource-dir>/<story>/story-<story>-segmented.csv
unrated/<datasource-dir>/<story>/matches/<sub>-recall-<story>-matched.csv
```

To rsync as your own login without sudo, give the exchange dir a shared group:

```bash
sudo groupadd benchmark-sync
sudo usermod -aG benchmark-sync rbench            # the service
sudo usermod -aG benchmark-sync "$(id -un)"       # you, the admin; re-login after

# group-own the benchmark dir; setgid so new files inherit the group
sudo chgrp -R benchmark-sync /srv/rbench/benchmark
sudo chmod -R 2770 /srv/rbench/benchmark

# let your login traverse into the dir without listing /srv/rbench
sudo chmod o+x /srv/rbench
```

Then a plain rsync works both ways (replace `you@HOST`):

```bash
rsync -a ./unrated/  you@HOST:/srv/rbench/benchmark/unrated/    # push recall inputs in
rsync -a you@HOST:/srv/rbench/benchmark/rated/  ./rated/        # pull rated results out
```

The **training answer keys behind `/admin/check` ship with the package**. To use
different keys, put a `training_key/` folder inside `<benchmark-dir>`; it takes
precedence over the bundled copy. `/admin/check` shows which folder it read.

---

## Migrating from a narRaters deployment

The tool used to run as `narraters serve --benchmark`. The names changed and
there is no fallback to the old ones:

| narRaters                         | rBench rating tool                          |
| --------------------------------- | ------------------------------------------- |
| `pip install narraters[deploy]`   | `pip install rbench-rating-tool`            |
| `narraters ...`                   | `rbench ...`                                |
| `~/.narraters/`                   | `~/.rbench_rating_tool/`                    |
| `NARRATERS_DATA_DIR`              | `RBENCH_RATING_TOOL_DATA_DIR`               |
| `NARRATERS_BENCHMARK_DIR`         | `RBENCH_RATING_TOOL_BENCHMARK_DIR`          |
| `NARRATERS_REQUIRE_AUTH`          | none (login is always on)                   |

To keep accounts, pass assignments, batch visibility and activity logs, copy the
account folder of the service user before starting the new service, e.g.

```bash
sudo -u narraters cp -a ~narraters/.narraters ~narraters/.rbench_rating_tool
```

(or into the new service user's home). The `benchmark/` tree itself is unchanged
and can be reused as is by pointing `--benchmark-dir` at it.

## Updating

```bash
sudo -u rbench /srv/rbench/.venv/bin/pip install --upgrade rbench-rating-tool
sudo systemctl restart rbench
```

## Troubleshooting

| Symptom                      | Check                                                                                                     |
| ---------------------------- | --------------------------------------------------------------------------------------------------------- |
| Service won't start          | `journalctl -u rbench -e`; common causes: wrong `--rbench-bin` path or a workspace permission issue.      |
| 502 from Caddy               | App not listening: confirm `systemctl status rbench` is active and the port matches the Caddyfile.        |
| No certificate / TLS errors  | The DNS A record must resolve to this server, and ports 80/443 must be open.                              |
| Overview lists no files      | Check `<benchmark-dir>/unrated/` follows the layout above and is readable by the service user.             |
| `Permission denied` on rsync | Re-login after joining `benchmark-sync`, and check the `chmod` steps above.                               |

## Security notes

- The app binds to `127.0.0.1` only; all external traffic goes through Caddy.
- Run the service as the dedicated unprivileged `rbench` user, not root.
- `rbench serve` enforces password login (Flask-Login session + scrypt-hashed
  passwords) with HTTPS-only session cookies.
