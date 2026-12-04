# Deploying

Production files for `~/apps/wayfinder` on the VM. The host's `cloudflared` routes the site to `http://localhost:8000` and `ssh.<your-domain>` to `ssh://localhost:22`, protected by Cloudflare Access.

```mermaid
flowchart LR
    Main[Push to main] --> Tests[pipeline.yml<br>lint-and-test, live-tests]
    Tests --> Image[pipeline.yml build-image<br>push to GHCR]
    Image --> Deploy[deploy.yml]
    Deploy -- "SSH through Cloudflare Access" --> Script[deploy.sh on the VM<br>pull and restart the app]
```

[deploy.sh](deploy.sh) is the only command the deploy key can run. It pulls the tag, restarts the app, waits until it is healthy and removes unused images of the app.

## Setup

1. Copy the files to the VM, make the script executable and add a `.env` with `ANTHROPIC_API_KEY` and `USER_ID_SECRET`. Copy later changes the same way; deploys only change the image.
   ```sh
   ssh <host> mkdir -p apps/wayfinder
   scp -r deploy/compose.yaml deploy/deploy.sh deploy/review <host>:apps/wayfinder/
   ssh <host> chmod +x apps/wayfinder/deploy.sh
   ```
2. Create an SSH key for deploys and add it to `~/.ssh/authorized_keys` on the VM, limited to the script:
   ```
   command="/home/ubuntu/apps/wayfinder/deploy.sh",restrict ssh-ed25519 AAAA... wayfinder-deploy
   ```
3. In Cloudflare Zero Trust, create a service token and add a Service Auth policy for it to the SSH Access application.
4. In GitHub, create a `production` environment that allows only `main`, with:
   - secrets `DEPLOY_SSH_KEY` (the private key, with LF line endings), `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`
   - variables `DEPLOY_HOST` (`ssh.<your-domain>`) and `DEPLOY_KNOWN_HOSTS` (the output of `ssh-keygen -F ssh.<your-domain>`)

> [!WARNING]
> If your SSH agent holds the deploy key, pin your own key for the host with `IdentityFile` and `IdentitiesOnly yes`. Otherwise a login can use the deploy key, which runs a deploy and disconnects.

## Reviewing transcripts

Start [Datasette](https://datasette.io) only while reviewing, in `~/apps/wayfinder` on the VM:

```sh
docker compose --profile debug up -d datasette   # open through ssh -L 8001:127.0.0.1:8001 <host>
docker compose stop datasette
```

- It has facets for rating, error, model and tools, and two saved queries: newest answers (filter by rating or text) and one chat in order. It listens on 127.0.0.1 only and has no tunnel route.
- The volume is writable for Datasette only so SQLite can create its WAL index; Datasette reads with read-only connections and has no write plugins.
