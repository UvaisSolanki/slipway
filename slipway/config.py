"""Settings, all from the environment."""
import os

INSTANCE = os.environ.get("SLIPWAY_INSTANCE", "slipway")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
ALLOWED_REPOS = [r.strip() for r in os.environ.get("SLIPWAY_ALLOWED_REPOS", "").split(",") if r.strip()]

# Limits applied to every app container.
APP_MEMORY = int(os.environ.get("SLIPWAY_APP_MEMORY_MB", "256")) * 1024 * 1024
APP_CPUS = float(os.environ.get("SLIPWAY_APP_CPUS", "0.5"))
APP_PIDS = int(os.environ.get("SLIPWAY_APP_PIDS", "128"))
# Off by default: on a laptop, outbound access also means access to services on the host.
APP_EGRESS = os.environ.get("SLIPWAY_APP_EGRESS", "0") == "1"

# App networks get a small block each from this range. Docker's own pools only fit about 30 networks
# for the whole machine, and other projects need those.
APP_SUBNETS = os.environ.get("SLIPWAY_APP_SUBNETS", "10.213.0.0/16")

BUILD_TIMEOUT = int(os.environ.get("SLIPWAY_BUILD_TIMEOUT", "900"))


def normalise_repo(url: str) -> str:
    return url.strip().removesuffix("/").removesuffix(".git").lower()


def repo_allowed(url: str) -> bool:
    """Exact match only. Prefix or wildcard matching is how allowlists leak."""
    return normalise_repo(url) in {normalise_repo(r) for r in ALLOWED_REPOS}

# Queue. A worker renews its lease while it works; when the lease runs out, the job is up for grabs.
LEASE_SECONDS = float(os.environ.get("SLIPWAY_LEASE_SECONDS", "15"))
MAX_ATTEMPTS = 3
LOG_LIMIT_BYTES = int(os.environ.get("SLIPWAY_LOG_LIMIT_BYTES", str(1024 * 1024)))

HEALTH_TIMEOUT = float(os.environ.get("SLIPWAY_HEALTH_TIMEOUT", "60"))
DRAIN_SECONDS = int(os.environ.get("SLIPWAY_DRAIN_SECONDS", "30"))
RECONCILE_SECONDS = float(os.environ.get("SLIPWAY_RECONCILE_SECONDS", "10"))
KEEP_IMAGES = 3  # including the live one
KEEP_DEPLOYMENTS = 50
