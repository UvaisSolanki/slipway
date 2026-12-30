# Status

All six slices of v1 are done and running locally.

| Slice | State |
| --- | --- |
| Build a repo and run it with limits | Done |
| Job queue, worker, crash recovery | Done |
| Routing, health checks, zero-downtime switch, rollback, repair | Done |
| API, login, sealed variables, GitHub webhook | Done, webhook tested with locally signed requests |
| Dashboard | Done |
| Measurements | Done, in [measurements.json](measurements.json) |

Not proven yet: a webhook delivered by GitHub itself. That needs a public address, which v1 does not have.
