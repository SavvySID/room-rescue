# Host Room Rescue

The public site explains the workflow, answers common questions and plays the recorded demonstration. A static host can serve it by itself. To run new bookings and use the operator desk, deploy the Linux service on a persistent host.

## Public website on a static host

From the repository root, run the following with Python 3.12 or newer.

```sh
python -m tools.build_site
```

Upload the contents of `dist/site/`, with `index.html` at the publish root. For a Git-connected static host, use that same command as the build command and `dist/site` as the publish directory. On systems that name the interpreter `python3`, use `python3 -m tools.build_site`. The export contains nine public files, including the MP4 and its poster, the Near Miss article, its two synthetic trace summaries and the desk launcher. It works at a domain root or a path prefix. It needs no API key, worker, database or JavaScript. Publish ordinary static files with their correct MIME types and support byte-range requests for seeking in the video.

### Vercel

Use the repository root as the Vercel project root. The included `vercel.json` runs the Python exporter and publishes `dist/site`. For a CLI deployment, `.vercelignore` allows only the public build inputs. The standalone site includes the workflow guide, FAQs and muted video. [Vercel project configuration](https://vercel.com/docs/project-configuration/vercel-json) · [Vercel deployment exclusions](https://vercel.com/docs/deployments/vercel-ignore)

To inspect a CLI upload before deploying, run `vercel deploy --dry --json` in the linked project. Its `files` list should contain thirteen entries covering the Vercel configuration, three HTML pages, CSS, three media files, two synthetic trace summaries, the exporter, the public-site helper and its package initializer.

Once the agent is reachable over HTTPS, set the Vercel build environment variable `ROOM_RESCUE_BACKEND_ORIGIN` to its public origin, such as `https://rooms.example.org`, and redeploy. **Start AI agent** opens the backend’s protected operator desk and its private-link dialog. Set `ROOM_RESCUE_SITE_ORIGIN` on the agent to the Vercel production origin so its Home and FAQ links return there. Both origins are public. Store the operator token only on the backend and in the operator’s password manager.

Standalone copies built without a backend origin point their Start button to the project’s stable launcher at `https://room-rescue-tau.vercel.app/launch.html`. Keep the backend origin configured on that canonical deployment. The launcher uses its build-time destination. Operators enter their private link on the desk itself.

A temporary PC-hosted demo can use a Cloudflare Quick Tunnel pointing at a dedicated hosted listener on loopback. Give the hosted service its own database and operator token and set `ROOM_RESCUE_PUBLIC_ORIGIN` to the tunnel’s exact HTTPS origin. Keep the PC awake while the desk is in use. If the tunnel receives a new hostname, update both the hosted service’s public origin and the Vercel backend origin, redeploy the website, and refresh the private operator shortcut. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/)

## Website and live agent on a Linux host

Use a Linux x86-64 or Arm64 host with Docker, a persistent local disk and a TLS reverse proxy. The native model runs on CPU. A host with 8 GiB available to the Linux environment is a practical starting point for the managed model and Chromium. The host also needs storage for the image, browser, approximately 1.12 GB of model weights, runtime and growing booking history. Keep one service replica per database. The service holds an exclusive ownership lock while processing the queue.

**Oracle Always Free.** In the tenancy's home region, choose an Always Free eligible Ubuntu Arm64 image and the `VM.Standard.A1.Flex` shape. One VM with 2 OCPUs, 12 GB RAM and a 50 GB boot volume fits the published free limits if that allowance is unused. Check existing allocations and capacity before creating the VM. Store the database on the persistent disk and keep backups. Oracle may reclaim idle Always Free instances. [Oracle Always Free resource limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

**1. Build the image and prepare the model.** Run these commands from the checkout on the deployment host. Choose a model-cache directory owned by the deployer and readable by UID 10001. The preparation script verifies both pinned downloads before extracting the native runtime. The service mounts the cache read-only.

```sh
docker build -t room-rescue:hosted .
model_cache="$HOME/.cache/room-rescue/models"
sh tools/prepare-model-linux.sh "$model_cache"
```

**2. Set the public address and operator secret.** Replace the example domain with your own. The secret grants control over every case in this single-operator sandbox. Save it in the host's secret manager or create the protected local environment file below. Reusing the file preserves operator and event-delivery credentials across restarts.

```sh
public_origin=https://rooms.example.org
secret_file="$HOME/.config/room-rescue/host.env"
install -d -m 700 "$(dirname "$secret_file")"
if [ ! -f "$secret_file" ]; then
  (umask 077 && python3 -c 'import secrets; print("ROOM_RESCUE_OPERATOR_TOKEN="+secrets.token_urlsafe(32))' > "$secret_file")
fi
```

**3. Start the service.** The hosted process and image listen on loopback by default. The command below explicitly enables the container network interface so Docker can forward traffic, then publishes the host port on loopback for the TLS reverse proxy. Chromium reaches the worker portal on a separate loopback port inside the container. The SQLite volume is created on first use.

```sh
docker run -d --name room-rescue --restart unless-stopped --init --shm-size=256m \
  -p 127.0.0.1:8080:8080 \
  -e ROOM_RESCUE_BIND=0.0.0.0 \
  --env-file "$secret_file" -e ROOM_RESCUE_PUBLIC_ORIGIN="$public_origin" \
  --mount type=volume,source=room-rescue-data,target=/data \
  --mount "type=bind,source=$model_cache,target=/opt/room-rescue-model,readonly" \
  room-rescue:hosted
```

For the explicit rules walkthrough, skip model preparation, omit the cache mount and supply `-e ROOM_RESCUE_MODEL=rules`. This runs real Chromium and booking writes with a deterministic notice classifier. The full local-model configuration requires the model cache and reports missing files at startup.

The owned model gets a fresh credential on every launch and inherits an allowlist of OS paths, temporary-directory and locale settings. Linux passes the credential through an anonymous pipe. Windows checks the model process ID before writing to a local named pipe. A second, empty startup file appears only after the model has read the key. If the launcher dies earlier, the pinned server rejects the missing file and exits. Use a private temp directory for the Windows service account, especially on Python 3.12.0–3.12.3. Neither platform puts the credential in process arguments, the environment or a disk file. Accounts with process-inspection privileges can still read running process memory. [Python’s Windows directory permissions](https://docs.python.org/3.12/library/os.html#os.mkdir)

**4. Connect HTTPS.** Point your domain’s DNS at the proxy. For example, on a host running Caddy, use this site block with the same domain you set in `ROOM_RESCUE_PUBLIC_ORIGIN`. Caddy terminates TLS and passes the original Host header to the loopback backend. [Caddy reverse-proxy quick start](https://caddyserver.com/docs/quick-starts/reverse-proxy)

```caddyfile
rooms.example.org {
    reverse_proxy 127.0.0.1:8080
}
```

On a managed container platform, set `ROOM_RESCUE_BIND=0.0.0.0` behind its HTTPS ingress, use its exact public origin, supply the secret through its secret manager, and attach a persistent disk at `/data` writable by UID 10001. The service accepts the `PORT` assigned by the platform. A custom HTTP readiness probe should request `/healthz` with the public Host header. The bundled Docker health check does this automatically. The health response describes dispatcher availability. Starting and testing the model happens on the first real case.

## Check the deployment

1. Open the domain in a fresh browser. Expand an FAQ and play the video. The public homepage and media are available without credentials.
2. Visit `/healthz` through the public domain. A running dispatcher returns HTTP 200 and `{"status":"ok"}`. A 403 usually means the proxy sent a different Host or the configured origin differs from the browser’s address.
3. Build your private desk link in your password manager using `https://YOUR-DOMAIN/desk/#operator=YOUR_PRIVATE_TOKEN`. Use the token from the protected environment file or secret manager. On the desk, select **Operator sign in** and paste the full link. The desk checks it with a read-only request and signs in the current tab. You can also open the private link directly. Keep it out of public documentation.
4. In the desk, select **Lift outage** and publish a sandbox closure. Confirm **Cedar Studio**, the reopened receipt and the recorded step-free route. Use **Stop agent** to leave dispatch disarmed if the walkthrough is finished.

For an update, run `docker stop -t 30 room-rescue` before replacing the container with the same secret and volumes. Keep periodic backups of `/data`. An offline volume backup after shutdown captures the SQLite database and any pending Stop marker together. Removing the volume discards the saved reservations. Operator secret rotation requires issuing a fresh operator link and fresh credentials for outstanding bulletin deliveries. [Docker volumes](https://docs.docker.com/engine/storage/volumes/)

**Deployment rehearsal.** The `room-rescue:hosted` image ran as UID 10001 on Linux amd64 behind Caddy with a temporary, locally trusted TLS certificate. The public page and video byte ranges loaded over HTTPS. Chromium and the pinned local model processed a facilities bulletin, saved Cedar Studio and independently reopened its receipt. A replacement container recovered both the receipt and the operator’s Stop from the same SQLite volume. The image’s health check passed. These checks exercised a local HTTPS deployment.
