# Decisions

- **The worker uses Docker's HTTP API directly**, and the CLI only for `docker build` (BuildKit needs it). App variables travel in a request body, never on a command line or in a process environment.
- **Apps have no outbound network by default.** On a laptop, outbound access also reaches services on the host. `SLIPWAY_APP_EGRESS=1` turns it on for every app.
- **Containers have a read-only filesystem**, with a small in-memory `/tmp`. An image whose user is root is run as uid 10001 instead.
- **`VOLUME` lines in a Dockerfile become in-memory mounts**, because Docker would otherwise create volumes without our label.
- **Resources carry two labels**, one for Slipway and one for the instance, so a test run never mistakes a real install's containers for its own.
- **A deploy never reloads Caddy.** Measured here: under constant load each reload dropped 3 to 4 connections, for every app. Caddy instead reads each app's live address from a small file per request, and a switch is one atomic rename: 411 switches, 17,496 requests, 0 failures. Adding or deleting an app still reloads once.
- **Caddy's admin API is a unix socket** shared only with the worker, because Caddy sits on every app's network.
- **Health checks run from inside the Caddy container**, along the path real traffic takes, so the worker never joins an app's network.
- **"Finished its requests" is measured, not guessed**: no open connections from Caddy to the old container, up to 30 seconds.
- **"Keep the last 3" counts the live image**, so there are up to two versions to roll back to.
- **A retried job starts again from the top.** If the build had finished, its image is reused.
- **App variables are sealed with a public key.** The API can encrypt but not decrypt; only the worker has the private key. Each deployment keeps its own sealed copy, so a rollback also restores the variables that version ran with.
- **Webhook repeats are matched on delivery id and on body hash.** GitHub does not sign the id header, so the id alone would allow a replay.
- **Visitors see builds and history, not variable names or an app's own output.** Known variable values of 4 characters or more are replaced in every log line.
- **One admin password, no user table.** Sessions are stored hashed and last 7 days.
- **Deleting an app only deletes its row.** The repair loop then removes whatever no longer belongs.
- **App networks get `/28` blocks from `10.213.0.0/16`.** Docker's default pools fit about 30 networks for the whole machine, and other projects need them.
- **The lease is 15 seconds.** Shorter recovers faster but risks taking a job from a worker that is only slow.
