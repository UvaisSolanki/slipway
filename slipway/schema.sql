create table if not exists apps (
    id          bigserial primary key,
    slug        text not null unique,
    repo_url    text not null,
    branch      text not null default 'main',
    port        int  not null default 8080,
    health_path text not null default '/health',
    env         jsonb not null default '{}',  -- {name: sealed value}
    created_at  timestamptz not null default now()
);

-- This table is both the job queue and the history.
-- queued -> building -> checking -> live -> retired, or failed / superseded.
create table if not exists deployments (
    id             bigserial primary key,
    app_id         bigint not null references apps on delete cascade,
    kind           text not null check (kind in ('deploy', 'rollback')),
    trigger        text not null,
    status         text not null default 'queued'
                   check (status in ('queued', 'building', 'checking', 'live', 'retired', 'failed', 'superseded')),
    commit_sha     text,
    commit_message text,
    image          text,             -- null once the image has been cleaned up
    source_id      bigint,           -- for a rollback: the deployment it returns to
    env            jsonb not null default '{}',
    error          text,
    worker_id      text,
    lease_until    timestamptz,
    attempt        int not null default 0,
    created_at     timestamptz not null default now(),
    started_at     timestamptz,
    built_at       timestamptz,
    live_at        timestamptz,
    finished_at    timestamptz
);

-- The rules live here, so no race between workers can break them.
create unique index if not exists one_waiting_per_app on deployments (app_id) where status = 'queued';
create unique index if not exists one_active_per_app  on deployments (app_id) where status in ('building', 'checking');
create unique index if not exists one_live_per_app    on deployments (app_id) where status = 'live';
create index if not exists deployments_by_app on deployments (app_id, id desc);

create table if not exists log_lines (
    id            bigserial primary key,
    deployment_id bigint not null references deployments on delete cascade,
    stream        text not null,     -- 'system', 'build' or 'app'
    line          text not null,
    at            timestamptz not null default now()
);
create index if not exists log_lines_by_deployment on log_lines (deployment_id, id);

create table if not exists sessions (
    token_hash text primary key,
    expires_at timestamptz not null
);

-- Both columns are unique. The id header is not covered by the signature, so a captured request
-- could be replayed under a new id; its body would still match.
create table if not exists webhook_deliveries (
    delivery_id text primary key,
    body_hash   text not null unique,
    at          timestamptz not null default now()
);
