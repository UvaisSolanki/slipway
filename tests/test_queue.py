import uuid

import pytest

from slipway import db, engine, jobs

from .helpers import finished, kill_worker, live, log, make_app, push, queue, row, running, slow_build, sql, wait


def test_worker_killed_mid_build_another_finishes_the_job():
    app = make_app("a", slow_build())
    d = queue(app)
    first = wait(lambda: any("sleep" in line for line in log(d)) and row(d)["worker_id"], what="the build to start")
    cid = kill_worker(first)
    try:
        done = live(d)
        assert done["worker_id"] != first
        assert done["attempt"] == 2
        assert len(running("a")) == 1
    finally:
        engine.start(cid)


def test_two_pushes_at_once_newest_wins_and_running_deploy_is_not_disturbed():
    app = make_app("b", slow_build(5))
    running_one = queue(app)
    wait(lambda: row(running_one)["status"] == "building")
    second = queue(app, sha=push("b", 2))
    third_sha = push("b", 3)
    third = queue(app, sha=third_sha)
    assert row(second)["status"] == "superseded"
    assert finished(running_one)["status"] in ("live", "retired")
    assert finished(third)["commit_sha"] == third_sha
    assert log(second) == []


def test_database_refuses_two_active_deploys_for_one_app():
    app = make_app("c")
    insert = "insert into deployments (app_id, kind, trigger, status, lease_until) values (%s, 'deploy', 't', 'building', now() + interval '1 hour')"
    sql(insert, app)
    try:
        with pytest.raises(Exception, match="one_active_per_app"):
            sql(insert, app)
    finally:
        sql("delete from apps where id = %s", app)


def test_worker_that_lost_its_lease_cannot_write():
    app = make_app("d")
    # Built by hand so the platform's own workers never see it as claimable.
    d = sql("insert into deployments (app_id, kind, trigger, status, worker_id, attempt, lease_until)"
            " values (%s, 'deploy', 't', 'building', 'old', 1, now() + interval '1 hour') returning *", app)[0]
    app_row = sql("select slug, repo_url, branch, port, health_path from apps where id = %s", app)[0]
    job = jobs.Job(db.connect(), {**d, **app_row})
    sql("update deployments set worker_id = %s, attempt = 2 where id = %s", uuid.uuid4().hex, d["id"])
    with pytest.raises(jobs.LostLease):
        job.update(status="live")
    assert job.cancel.wait(5), "the heartbeat should notice and cancel the work"
    sql("delete from apps where id = %s", app)
