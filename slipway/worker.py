"""Claims jobs and runs them. Run as many of these as you like."""
import signal
import socket
import threading
import time
import traceback
import uuid

import psycopg

from . import config, db, deploy, jobs, reconcile

stop = threading.Event()
current: jobs.Job | None = None


def _on_signal(*_):
    stop.set()
    if current:
        current.stopping = True
        current.cancel.set()


def run(job: jobs.Job):
    try:
        old = deploy.execute(job)
    except jobs.LostLease:
        print(f"deployment {job.id}: taken over by another worker", flush=True)
    except Exception as e:
        if job.stopping:
            job.release()
        elif not job.cancel.is_set():
            traceback.print_exc()
            job.fail(str(e) or type(e).__name__)
            deploy.discard(job)
    else:
        job.close()
        try:
            deploy.retire(job, old)
        except Exception:
            traceback.print_exc()  # the new version is live; the next reconcile finishes the tidying
    finally:
        job.close()


def tidy(conn):
    try:
        reconcile.reconcile(conn)
    except psycopg.Error:
        raise
    except Exception:
        traceback.print_exc()  # for example Docker or Caddy still starting; tried again shortly


def main():
    global current
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
    db.migrate()
    conn = db.connect()
    print(f"worker {worker_id} ready", flush=True)
    tidy(conn)
    tidied = time.monotonic()
    # A lost database ends the process; the restart policy brings it back and leases cover the job.
    while not stop.is_set():
        current = jobs.claim(conn, worker_id)
        if current:
            run(current)
            current = None
        elif time.monotonic() - tidied > config.RECONCILE_SECONDS:
            tidy(conn)
            tidied = time.monotonic()
        else:
            stop.wait(0.5)  # ponytail: polling; LISTEN/NOTIFY if half a second ever matters


if __name__ == "__main__":
    main()
