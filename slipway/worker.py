"""Claims jobs and runs them. Run as many of these as you like."""
import signal
import socket
import threading
import traceback
import uuid

from . import db, deploy, jobs

stop = threading.Event()
current: jobs.Job | None = None


def _on_signal(*_):
    stop.set()
    if current:
        current.stopping = True
        current.cancel.set()


def run(job: jobs.Job):
    try:
        deploy.execute(job)
    except jobs.LostLease:
        print(f"deployment {job.id}: taken over by another worker", flush=True)
    except Exception as e:
        if job.stopping:
            job.release()
        elif not job.cancel.is_set():
            traceback.print_exc()
            job.fail(str(e) or type(e).__name__)
            deploy.discard(job)
    finally:
        job.close()


def main():
    global current
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
    db.migrate()
    conn = db.connect()
    print(f"worker {worker_id} ready", flush=True)
    # A lost database ends the process; the restart policy brings it back and leases cover the job.
    while not stop.is_set():
        current = jobs.claim(conn, worker_id)
        if current:
            run(current)
            current = None
        else:
            stop.wait(0.5)  # ponytail: polling; LISTEN/NOTIFY if half a second ever matters


if __name__ == "__main__":
    main()
