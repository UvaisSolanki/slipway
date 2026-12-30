import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { type App, type Deployment, type State, call, duration, isActive, version } from "./api";
import { Log } from "./Log";
import { Scene, headline, incoming } from "./Scene";

/** #/app/deployment, so a refresh or a shared link lands in the same place. */
function useRoute(): [string | undefined, number | undefined] {
  const read = () => window.location.hash.slice(2).split("/");
  const [parts, setParts] = useState(read);
  useEffect(() => {
    const on = () => setParts(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return [parts[0] || undefined, Number(parts[1]) || undefined];
}

export default function Dashboard() {
  const [state, setState] = useState<State | null>(null);
  const [offline, setOffline] = useState(false);
  const [problem, setProblem] = useState("");
  const [open, setOpen] = useState<"login" | "add" | "settings" | null>(null);
  const [slug, picked] = useRoute();

  const refresh = useCallback(async () => {
    try {
      setState(await call<State>("GET", "/state"));
      setOffline(false);
    } catch {
      setOffline(true);
    }
  }, []);
  const busy = state?.apps.some((a) => a.deployments.some(isActive));
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, busy ? 700 : 2500);
    return () => clearInterval(timer);
  }, [refresh, busy]);

  const act = async (work: () => Promise<unknown>) => {
    setProblem("");
    try {
      await work();
      await refresh();
    } catch (e) {
      setProblem((e as Error).message);
    }
  };

  if (!state) return <main className="blank">{offline ? "Cannot reach the Slipway server. Trying again" : ""}</main>;
  const app = state.apps.find((a) => a.slug === slug) ?? state.apps[0];
  const close = () => setOpen(null);

  return (
    <>
      <header>
        <h1>Slipway</h1>
        <nav aria-label="Apps">
          {state.apps.map((a) => (
            <a key={a.id} href={`#/${a.slug}`} aria-current={a === app ? "page" : undefined}>{a.slug}</a>
          ))}
          {state.admin && <button className="quiet" onClick={() => setOpen("add")}>Add app</button>}
        </nav>
        {state.admin
          ? <button className="quiet" onClick={() => act(() => call("POST", "/logout"))}>Log out</button>
          : <button className="quiet" onClick={() => setOpen("login")}>Log in</button>}
      </header>
      {(offline || problem) && (
        <p className="problem" role="alert">
          {offline ? "Cannot reach the Slipway server. Your apps keep running; this page will catch up." : problem}
          {!offline && <button className="quiet" onClick={() => setProblem("")}>Dismiss</button>}
        </p>
      )}
      {app
        ? <AppView key={app.id} app={app} admin={state.admin} picked={picked} act={act} settings={() => setOpen("settings")} />
        : (
          <main className="blank">
            <h2>No apps yet</h2>
            {state.admin
              ? <><p>Add a repo that has a Dockerfile, then deploy it.</p><button className="primary" onClick={() => setOpen("add")}>Add app</button></>
              : <><p>Log in to add the first one.</p><button className="primary" onClick={() => setOpen("login")}>Log in</button></>}
          </main>
        )}
      {open === "login" && <LoginForm close={close} done={refresh} />}
      {open === "add" && <AddForm repos={state.repos} close={close} done={refresh} />}
      {open === "settings" && app && state.admin && <Settings app={app} close={close} done={refresh} />}
    </>
  );
}

function AppView({ app, admin, picked, act, settings }: {
  app: App; admin: boolean; picked?: number; act: (w: () => Promise<unknown>) => void; settings: () => void;
}) {
  const all = app.deployments;
  const { title, detail } = headline(app.slug, all);
  const live = all.find((d) => d.status === "live");
  const latest = incoming(all) ?? live ?? all[0];
  const shown = all.find((d) => d.id === picked) ?? latest;
  const url = `http://${app.slug}.localhost${window.location.port && `:${window.location.port}`}`;

  return (
    <main>
      <section className="top">
        <div aria-live="polite">
          <h2>{title}</h2>
          <p>{detail}</p>
        </div>
        <div className="actions">
          {live && <a className="button" href={url} target="_blank" rel="noreferrer">Open {app.slug}.localhost</a>}
          {admin && <button className="button" onClick={settings}>Settings</button>}
          {admin && <button className="primary" onClick={() => {
            window.location.hash = `#/${app.slug}`;
            act(() => call("POST", `/apps/${app.slug}/deploy`));
          }}>Deploy {app.branch}</button>}
        </div>
      </section>
      <Scene deployments={all} />
      <div className="below">
        <section className="logs">
          <h3>{shown ? `Log of ${version(shown)}` : "Log"}</h3>
          {shown ? <Log deployment={shown.id} /> : <p>The build log appears here, line by line, during a deploy.</p>}
        </section>
        <section className="history">
          <h3>History</h3>
          {!all.length && <p>Each deploy is listed here, with a way back to recent versions.</p>}
          <ol>
            {all.map((d) => (
              <Row key={d.id} d={d} all={all} href={`#/${app.slug}/${d.id}`} current={d === shown}
                   back={admin && d.status === "retired" && d.image_kept && sameImageNewest(d, all)
                     ? () => {
                         window.location.hash = `#/${app.slug}`;
                         act(() => call("POST", `/apps/${app.slug}/rollback`, { deployment: d.id }));
                       }
                     : undefined} />
            ))}
          </ol>
        </section>
      </div>
    </main>
  );
}

/** After a rollback one version has several rows; offer it once, and never the one already live. */
function sameImageNewest(d: Deployment, all: Deployment[]): boolean {
  const root = (x: Deployment): number => {
    const from = x.source_id && all.find((y) => y.id === x.source_id);
    return from ? root(from) : x.source_id ?? x.id;
  };
  return all.find((x) => x.image_kept && ["live", "retired"].includes(x.status) && root(x) === root(d)) === d;
}

const WORDS: Record<Deployment["status"], string> = {
  queued: "Waiting", building: "Building", checking: "Checking", live: "Live",
  retired: "Replaced", failed: "Failed", superseded: "Skipped for a newer push",
};

function Row({ d, all, href, current, back }: {
  d: Deployment; all: Deployment[]; href: string; current: boolean; back?: () => void;
}) {
  const source = d.source_id && all.find((x) => x.id === d.source_id);
  const how = d.kind === "rollback" ? `Switched back${source ? ` to #${source.id}` : ""}` : d.trigger === "push" ? "Pushed" : "Deployed by hand";
  const took = d.live_at && duration(d.started_at, d.live_at);
  return (
    <li className={d.status}>
      <a href={href} aria-current={current || undefined}>
        <strong>{version(d)}</strong>
        <span className="what">{d.commit_message ?? "Latest commit"}</span>
        <span className="when">{WORDS[d.status]}. {how} {duration(d.created_at, null)} ago{took && `, live in ${took}`}</span>
      </a>
      {back && <button className="button" onClick={back} aria-label={`Switch back to ${version(d)}`}>Switch back</button>}
    </li>
  );
}

// --- dialogs -------------------------------------------------------------------

function Dialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => ref.current?.showModal(), []);
  return (
    <dialog ref={ref} onClose={close} aria-label={title}>
      <h2>{title}</h2>
      {children}
      <form method="dialog" className="shut"><button className="quiet">Close</button></form>
    </dialog>
  );
}

function useSubmit(work: (form: FormData) => Promise<unknown>) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const onSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    setBusy(true);
    setError("");
    try {
      await work(new FormData(form));
      form.reset();
    } catch (err) {
      setError((err as Error).message);
    }
    setBusy(false);
  };
  return { onSubmit, busy, error: error && <p className="error" role="alert">{error}</p> };
}

type FormProps = { close: () => void; done: () => Promise<void> };

function LoginForm({ close, done }: FormProps) {
  const f = useSubmit(async (form) => {
    await call("POST", "/login", { password: form.get("password") });
    await done();
    close();
  });
  return (
    <Dialog title="Log in" close={close}>
      <form onSubmit={f.onSubmit}>
        <label>Password<input name="password" type="password" autoComplete="current-password" required autoFocus /></label>
        {f.error}
        <button className="primary" disabled={f.busy}>Log in</button>
      </form>
    </Dialog>
  );
}

function AddForm({ repos, close, done }: FormProps & { repos: string[] }) {
  const f = useSubmit(async (form) => {
    const v = Object.fromEntries(form) as Record<string, string>;
    await call("POST", "/apps", { ...v, port: Number(v.port) });
    await done();
    window.location.hash = `#/${v.slug}`;
    close();
  });
  return (
    <Dialog title="Add app" close={close}>
      <form onSubmit={f.onSubmit}>
        <label>Name<input name="slug" required pattern="[a-z][a-z0-9\-]{0,30}" autoFocus autoComplete="off" />
          <small>Lowercase letters, digits and dashes. It becomes the address: name.localhost</small></label>
        <label>Repo<select name="repo_url" required>{repos.map((r) => <option key={r}>{r}</option>)}</select>
          <small>Only repos listed in SLIPWAY_ALLOWED_REPOS can be built.</small></label>
        <label>Branch<input name="branch" defaultValue="main" required /></label>
        <label>Port the app listens on<input name="port" type="number" min="1" max="65535" defaultValue="8080" required /></label>
        <label>Health check path<input name="health_path" defaultValue="/health" required pattern="/.*" /></label>
        {f.error}
        <button className="primary" disabled={f.busy}>Add app</button>
      </form>
    </Dialog>
  );
}

function Settings({ app, close, done }: FormProps & { app: App }) {
  const save = useSubmit(async (form) => {
    await call("PATCH", `/apps/${app.slug}/env`, { set: { [String(form.get("name"))]: form.get("value") } });
    await done();
  });
  const remove = useSubmit(async (form) => {
    await call("PATCH", `/apps/${app.slug}/env`, { unset: [form.get("name")] });
    await done();
  });
  const drop = useSubmit(async (form) => {
    if (form.get("confirm") !== app.slug) throw new Error(`Type ${app.slug} to confirm`);
    await call("DELETE", `/apps/${app.slug}`);
    window.location.hash = "";
    await done();
    close();
  });
  return (
    <Dialog title={`${app.slug} settings`} close={close}>
      <dl>
        <dt>Repo</dt><dd>{app.repo_url}, branch {app.branch}</dd>
        <dt>Health check</dt><dd>{app.health_path} on port {app.port}</dd>
        <dt>Webhook</dt><dd>/api/webhook, JSON, push events</dd>
      </dl>
      <h3>Variables</h3>
      <p>Values are encrypted when saved and never shown again. Changes apply from the next deploy.</p>
      <ul className="vars">
        {app.env_names?.map((name) => (
          <li key={name}><code>{name}</code>
            <form onSubmit={remove.onSubmit}><input type="hidden" name="name" value={name} />
              <button className="quiet" disabled={remove.busy} aria-label={`Remove ${name}`}>Remove</button></form></li>
        ))}
      </ul>
      {remove.error}
      <form onSubmit={save.onSubmit}>
        <label>Name<input name="name" required pattern="[A-Za-z_][A-Za-z0-9_]*" autoComplete="off" /></label>
        <label>Value<input name="value" type="password" autoComplete="new-password" /></label>
        {save.error}
        <button className="primary" disabled={save.busy}>Save variable</button>
      </form>
      <h3>Delete this app</h3>
      <p>Stops it and removes its container, images and history. The repo is not touched.</p>
      <form onSubmit={drop.onSubmit}>
        <label>Type {app.slug} to confirm<input name="confirm" required autoComplete="off" /></label>
        {drop.error}
        <button className="danger" disabled={drop.busy}>Delete {app.slug}</button>
      </form>
    </Dialog>
  );
}
