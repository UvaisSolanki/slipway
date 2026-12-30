# Decisions

- **The worker uses Docker's HTTP API directly**, and the CLI only for `docker build` (BuildKit needs it). App variables travel in a request body, never on a command line or in a process environment.
- **Apps have no outbound network by default.** On a laptop, outbound access also reaches services on the host. `SLIPWAY_APP_EGRESS=1` turns it on for every app.
- **Containers have a read-only filesystem**, with a small in-memory `/tmp`. An image whose user is root is run as uid 10001 instead.
- **`VOLUME` lines in a Dockerfile become in-memory mounts**, because Docker would otherwise create volumes without our label.
- **Resources carry two labels**, one for Slipway and one for the instance, so a test run never mistakes a real install's containers for its own.
