# Deploying the API to a VPS

The API runs in Docker behind [Caddy](https://caddyserver.com), which gets and renews the HTTPS
certificate by itself. Phones and the web app call `https://<api-domain>`. The database and
sign-in stay on Supabase (UAT: project `yczqqqyypyictlvdncgv`).

```
phone / browser ──https──> Caddy (VPS :443) ──> api container :8000 ──> Supabase (Postgres, Auth)
                                                      └──> Groq (models)
```

## 1. Prepare the server (once)

Ubuntu 22.04 or 24.04, at least 1 vCPU and 2 GB RAM. Logged in as a user with sudo:

```sh
# Docker
curl -fsSL https://get.docker.com | sudo sh

# Firewall: SSH, HTTP (certificate check) and HTTPS only
sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw --force enable
```

Use SSH keys, not passwords: from your PC, `ssh-copy-id <user>@<server-ip>`.

## 2. Point a domain at the server

Create an `A` record, for example `api-uat.<your-domain>` → `<server-ip>`.

No domain yet? `<server-ip>.sslip.io` (for example `203.0.113.7.sslip.io`) points at the IP
automatically, and Caddy can get a certificate for it.

## 3. Deploy (every release)

From the repo root in Git Bash, with `.env.uat` filled in:

```sh
bash deploy/deploy.sh <user>@<server-ip> api-uat.<your-domain> uat
```

The script uploads the code and the settings file (into `/opt/daftar/secrets`, which only the
deploy user can open), builds the image on the server, restarts, and checks
`https://<api-domain>/health`.

Then put the address into the app: `apps/mobile/env/uat.json` → `API_BASE_URL`.

## 4. Settings on the server

`.env.uat` becomes `/opt/daftar/secrets/api.env`. It holds the Groq key and the UAT
database URL, so it never goes into git or the Docker image. For the web app, add its address to
`CORS_ORIGINS` there.

## Day-to-day

```sh
ssh <user>@<server-ip>
cd /opt/daftar
sudo docker compose ps                  # status
sudo docker compose logs -f api         # API logs
sudo docker compose restart api         # restart after editing secrets/api.env
sudo docker compose logs -f watcher     # daily deadline check (06:00 Dubai)
sudo docker compose exec watcher python -m app.agents.watcher   # run the check now
```

## Cost

The VPS you already have, plus Supabase free tier for UAT. Groq free tier allows about 2–3
document reads a minute; move to the Dev tier (pay per use) before judges test.
