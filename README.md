# Slipway

A small self-hosted deployment platform. Push to GitHub, and it builds the app, checks that it is healthy, and puts it live at its own address, with streaming logs and one-click rollback.

![A push is built, checked and goes live. A broken version stops on the ramp while the old one keeps serving. Then a rollback.](docs/demo.gif)

Every version is a ship on a slipway. It is built and checked on the ramp, and only touches the water once it is healthy. The version already afloat keeps serving until then. In the recording, the second push is broken on purpose.

## What it does

- **Deploys without dropping requests.** The new version starts beside the old one. Traffic moves only after two passed health checks, and the old version finishes its open requests before it stops.
- **Survives crashes.** Jobs live in PostgreSQL. If a worker dies in the middle of a build, another one picks the job up.
- **Rolls back without rebuilding**, to any of the last 3 images.
- **Repairs itself.** On startup and every few seconds it compares the database with what Docker is running, and fixes the differences.
- **Streams logs live**, picks up where it left off after a refresh, and caps each log at 1 MB.

An app is one repo with a `Dockerfile`, a port, a health check path and environment variables.

## How it fits together

```mermaid
flowchart LR
    GH[GitHub webhook] --> C
    B[Browser] --> C[Caddy]
    C -->|slipway.localhost| API[Control API]
    API --> DB[(PostgreSQL<br/>state and job queue)]
    W[Workers] --> DB
    W -->|socket| D[Docker]
    W -->|route files| C
    D -.runs.-> A1 & A2
    C -->|hello.localhost| A1[hello<br/>own network]
    C -->|shop.localhost| A2[shop<br/>own network]
```

Only the workers can use Docker, because access to Docker is effectively root on the machine. The API can write to the database and nothing else.

A deploy moves through `queued`, `building`, `checking` and `live`. Unique indexes in PostgreSQL allow one active, one waiting and one live deployment per app, so two workers cannot break those rules however they race. The reasons behind the less obvious choices are in [docs/DECISIONS.md](docs/DECISIONS.md).

## Run it

You need Docker with Compose, and port 80 free (or set `SLIPWAY_HTTP_PORT` in `.env`).

```sh
git clone https://github.com/UvaisSolanki/slipway && cd slipway

# Create .env with fresh secrets. This prints the dashboard password once.
docker build -t slipway-setup --target base .
docker run --rm -v "${PWD}:/out" slipway-setup python -m slipway.cli init

docker compose up -d --build --wait

# Put a sample app in a local repo, so you can try everything without GitHub.
docker compose exec worker python -m slipway.cli push-sample --version 1
```

Open <http://slipway.localhost>, log in, choose **Add app**, name it `hello` and deploy it. It appears at <http://hello.localhost>.

To act out a push from GitHub, commit another version and send the same signed request GitHub would:

```sh
docker compose exec worker python -m slipway.cli push-sample --version 2   # prints the commit
docker compose exec api python -m slipway.cli webhook --sha <commit>
```

Add `--broken` to the first command to see a failed deploy.

**Your own repos:** list them in `SLIPWAY_ALLOWED_REPOS` in `.env`, separated by commas, and run `docker compose up -d` again. For automatic deploys, add a webhook on GitHub for push events, with content type `application/json`, the `SLIPWAY_WEBHOOK_SECRET` from `.env`, and the address `/api/webhook`. GitHub must be able to reach that address, so on a laptop you need a tunnel.

**Tests:** `./test.sh` starts two throwaway copies of the platform and runs the suite against real containers. It uses its own labels and leaves everything else on the machine alone.

## Measurements

Measured with `./test.sh measure` on one laptop (Windows 11, Docker Desktop, 16 threads), against real containers with production timings. Raw results: [docs/measurements.json](docs/measurements.json).

**20 deploys under constant traffic**, 368 requests a second from 12 clients, nothing retried:

| | During deploys | No deploys |
| --- | --- | --- |
| Requests failed | **0 of 27,873** | |
| Latency, median | 5.2 ms | 3.2 ms |
| Latency, 99th percentile | 50 ms | 30 ms |
| Latency, worst | 76 ms | 47 ms |

A deploy of the small sample app took 3.3 s from request to live (median, build layers mostly cached).

**Worker killed in the middle of an 8 second build**, 3 runs:

| | Median | Worst |
| --- | --- | --- |
| Another worker picks it up | 14.4 s | 14.9 s |
| The app is live | 26.5 s | 26.9 s |

Most of that is waiting for the dead worker's 15 second lease to run out, and then the build starts again.

**Rollback**, 10 runs, from request until visitors get the old version: median 2.3 s, worst 2.6 s. Most of it is starting the container and passing two health checks.

The first runs also had no failed requests, but 1% of them took a full second. The cause was the sample app: Python's built-in server only queues 5 waiting connections. Slipway makes that easier to hit, because Caddy opens a new connection to the app for every request. Raising the queue to 128 brought the 99th percentile from 1,012 ms to 50 ms. An app of yours with a very short queue would see the same stalls.

## Security

- Only repos on the allowlist can be built. The API and the worker both check.
- Apps run as a normal user with no Linux capabilities, a read-only filesystem, and limits of 256 MB, half a CPU and 128 processes.
- Each app has its own network. It cannot reach the database, Caddy's admin API, other apps or the internet.
- Variables are encrypted with a public key. The API cannot decrypt them, and known values are hidden in logs.
- Webhook signatures are checked before anything is read, and repeated or replayed deliveries are ignored.
- Slipway labels everything it creates and refuses to stop or delete anything without its label. It never prunes.

## Limits

- One machine, and no HTTPS. It is built for a laptop and listens on 127.0.0.1 only. Do not put it on the internet as it is.
- Adding or deleting an app reloads Caddy, which can drop a few connections under load, for every app. Deploys and rollbacks do not reload it.
- Caddy opens a new connection to the app for every request, which is how Slipway knows when an old version is finished. It costs a little latency.
- WebSockets and other long connections are cut 30 seconds after a deploy replaces the version they are on.
- Builds have a time limit but no CPU or memory limit, and they do have internet access. Only build code you trust.
- Docker's build cache is not labelled, so Slipway never cleans it up.
- Apps have no internet access by default. `SLIPWAY_APP_EGRESS=1` turns it on for all of them, and also lets them reach services on the host.
- An app can open the dashboard's public, read-only pages, because both sit behind the same Caddy.
- Apps have no persistent storage. Files written to `/tmp` are lost on every deploy.
- Anyone with access to Docker on the machine can read an app's variables with `docker inspect`.
- Values shorter than 4 characters are not hidden in logs.
- GitHub can deliver webhooks out of order. An older push that arrives late can replace a newer one.
- The webhook has been tested with requests signed the way GitHub signs them, not with GitHub itself.
