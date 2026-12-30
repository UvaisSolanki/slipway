"""Compare the database with what Docker is really running, and repair the difference."""
from . import config, deploy, engine, router


def reconcile(conn):
    if not conn.execute("select pg_try_advisory_lock(2) as ok").fetchone()["ok"]:
        return  # another worker is doing it
    try:
        _reconcile(conn)
    finally:
        conn.execute("select pg_advisory_unlock(2)")


def _reconcile(conn):
    # Docker first, database second: anything started in between is then already known to the database.
    containers = engine.list_containers("app")
    tags = engine.list_image_tags()
    networks = engine.list_networks()

    for d in conn.execute("select id from deployments where status = 'live'").fetchall():
        _ensure_running(conn, d["id"])
    with conn.transaction():
        router.sync(conn)

    # A version retired moments ago may still be finishing its requests.
    wanted = {str(r["id"]) for r in conn.execute(
        "select id from deployments where status in ('building', 'checking', 'live')"
        " or (status = 'retired' and finished_at > now() - %s * interval '1 second')", (config.DRAIN_SECONDS + 15,))}
    for c in containers:
        if c["Labels"].get("slipway.deployment") not in wanted:
            print(f"reconcile: removing leftover {c['Names'][0]}", flush=True)
            engine.remove_app(c["Id"])

    used = {r["image"] for r in conn.execute("select image from deployments where image is not null")}
    for tag in tags:
        if tag not in used and tag.rpartition(":")[2] not in wanted:
            engine.remove_image(tag)

    slugs = {r["slug"] for r in conn.execute("select slug from apps")}
    for n in networks:
        if n["Labels"].get("slipway.app") not in slugs:
            engine.remove_network(n["Name"])

    conn.execute(
        "delete from deployments where status in ('retired', 'failed', 'superseded') and image is null and id in ("
        " select id from (select id, row_number() over (partition by app_id order by id desc) as n from deployments) r"
        " where n > %s)", (config.KEEP_DEPLOYMENTS,))


def _ensure_running(conn, deployment: int):
    with conn.transaction():
        row = conn.execute(
            "select d.*, a.slug, a.port from deployments d join apps a on a.id = d.app_id"
            " where d.id = %s and d.status = 'live' for update of d skip locked", (deployment,)).fetchone()
        if row is None:
            return  # being replaced right now
        found = engine.inspect_container(router.container_name(row["slug"], deployment))
        if found and found["State"]["Running"]:
            return
        print(f"reconcile: restarting {row['slug']} (deployment {deployment})", flush=True)
        if found:
            engine.start(found["Id"])
        elif row["image"] and engine.check_image(row["image"], row["slug"]):
            deploy.start_app(row)
        else:
            conn.execute("update deployments set status = 'failed', image = null, finished_at = now(),"
                         " error = 'its container and image are gone; deploy again' where id = %s", (deployment,))
