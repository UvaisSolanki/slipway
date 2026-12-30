import { useLayoutEffect, useRef, useState } from "react";
import { type Deployment, duration, isActive, version } from "./api";

const LEAVING_MS = 20_000; // how long a replaced version stays in the picture, sailing off

/** The version coming down the ramp, or stuck on it. */
export function incoming(all: Deployment[]): Deployment | undefined {
  const active = all.find((d) => d.status === "building" || d.status === "checking") ?? all.find((d) => d.status === "queued");
  if (active) return active;
  const latest = all.find((d) => d.status !== "superseded");
  return latest?.status === "failed" ? latest : undefined;
}

function stage(d: Deployment): 0 | 1 | 2 | 3 {
  if (d.status === "live" || d.status === "retired") return 3;
  if (d.status === "queued") return 0;
  if (d.status === "checking" || (d.status === "failed" && (d.built_at || d.kind === "rollback"))) return 2;
  return 1;
}

export function Scene({ deployments }: { deployments: Deployment[] }) {
  const box = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(0);
  useLayoutEffect(() => {
    const el = box.current!;
    setW(el.clientWidth);
    const watch = new ResizeObserver(() => setW(el.clientWidth));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);

  const small = W < 640;
  const H = small ? 215 : 350;
  const water = H - (small ? 74 : 84);
  const shore = W * 0.57;
  const slope = Math.min((water - (small ? 78 : 118)) / shore, 0.24);
  const ground = (x: number) => water - (shore - x) * slope;
  const L = Math.min(Math.max(W * 0.2, 112), 250);
  const stops = [Math.max(W * 0.09, L / 2 + 6), W * 0.27, W * 0.45, W * 0.8];
  const labels = [Math.max(W * 0.09, 34), W * 0.27, W * 0.45];

  const next = incoming(deployments);
  const live = deployments.find((d) => d.status === "live");
  const waiting = deployments.find((d) => d.status === "queued" && d !== next);
  const leaving = deployments.filter(
    (d) => d.status === "retired" && d.finished_at && Date.now() - Date.parse(d.finished_at) < LEAVING_MS,
  );
  const ships = [...leaving, live, waiting, next].filter((d): d is Deployment => !!d).sort((a, b) => a.id - b.id);

  const place = (d: Deployment) => {
    const at = stage(d);
    if (at < 3) return `translate(${stops[at]}px, ${ground(stops[at])}px) rotate(${Math.atan(slope)}rad)`;
    return `translate(${d.status === "live" ? stops[3] : W + L}px, ${water + L * 0.055}px) rotate(0rad)`;
  };

  const shown = next ?? live;
  const at = shown ? stage(shown) : -1;
  const times = shown
    ? [
        shown.started_at && duration(shown.created_at, shown.started_at),
        shown.kind === "rollback" ? "skipped" : shown.started_at && duration(shown.started_at, shown.built_at ?? shown.finished_at),
        shown.live_at || at === 2
          ? duration(shown.built_at ?? shown.started_at, shown.live_at ?? shown.finished_at) : null,
      ]
    : [];

  return (
    <div ref={box} className="scene">
      {W > 0 && (
        <svg width={W} height={H} aria-hidden="true">
          <rect className="depth" x={shore} y={water} width={W - shore} height={H - water} />
          <path className="ramp" d={`M0 ${ground(0)} L${shore + 40} ${ground(shore + 40)} L${shore + 64} ${H} H0Z`} />
          {/* rails the cradle runs on */}
          <path className="rail" d={`M0 ${ground(0) + 5} L${shore + 38} ${ground(shore + 38) + 5}`} />
          {ships.map((d) => (
            <g key={d.id} className={`ship ${d.status}`} style={{ transform: place(d) }}>
              <Ship size={L} name={version(d)} cargo={[0, 3, 6, 6][stage(d)]} stuck={d.status === "failed"} />
            </g>
          ))}
          <path className="water" d={`M${shore} ${water} H${W} V${H} H${shore + 64} L${shore + 40} ${ground(shore + 40)}Z`} />
          <path className="surface" d={`M${shore} ${water} H${W}`} />
          {["Push", "Build", "Check"].map((name, i) => (
            <g key={name} className={`stop ${i < at ? "done" : i === at ? (shown!.status === "failed" ? "stuck" : "now") : ""}`}
               transform={`translate(${labels[i]}, ${ground(labels[i])})`}>
              <rect x="-5" y="12" width="10" height="4" />
              <text y={small ? 34 : 40}>{name}</text>
              {times[i] && <text className="time" y={small ? 51 : 60}>{times[i]}</text>}
            </g>
          ))}
          <g className={`stop afloat ${at === 3 ? "done" : ""}`} transform={`translate(${stops[3]}, ${water})`}>
            <text y={small ? 40 : 46}>Live</text>
            {live && <text className="time" y={small ? 57 : 66}>for {duration(live.live_at, null)}</text>}
          </g>
        </svg>
      )}
    </div>
  );
}

function Ship({ size, name, cargo, stuck }: { size: number; name: string; cargo: number; stuck: boolean }) {
  // Drawn 100 units long, keel on the origin.
  return (
    <g transform={`scale(${size / 100})`}>
      {Array.from({ length: 6 }, (_, i) => (
        <rect key={i} className={`cargo c${i % 3}`} style={{ opacity: i < cargo ? 1 : 0 }}
              x={-24 + (i % 3) * 19} y={i < 3 ? -28.5 : -36} width="18" height="7" />
      ))}
      <path className="bridge" d="M-45 -21 V-41 H-31 V-36 H-28 V-21Z" />
      <path className="glass" d="M-43 -38 H-33 V-35 H-43Z" />
      <path className="hull" d="M-49 -22 H50 L41 0 H-44 Q-49 -8 -49 -22Z" />
      <path className="keel" d="M-47.6 -7 H43.9 L41 0 H-44 Q-46.5 -3 -47.6 -7Z" />
      <text className="name" x="-2" y="-10">{name}</text>
      {stuck && <path className="flag" d="M-38 -41 V-56 L-24 -51.5 L-37 -47" />}
    </g>
  );
}

const capital = (s: string) => s[0].toUpperCase() + s.slice(1);

export function headline(slug: string, all: Deployment[]): { title: string; detail: string } {
  const next = incoming(all);
  const live = all.find((d) => d.status === "live");
  const serving = live ? `Version ${version(live)} keeps serving until then.` : "Nothing is live yet.";
  if (!all.length) return { title: `${slug} has not launched`, detail: "Deploy it to put the first version live." };
  if (next && isActive(next)) {
    const verb = { queued: "is waiting its turn", building: "is building", checking: "is being checked" }[next.status as "queued"];
    const again = next.attempt > 1 ? " A worker stopped, so another one took over." : "";
    return { title: `${version(next)} ${verb}`, detail: `${next.commit_message ? `“${next.commit_message}” ` : ""}${serving}${again}` };
  }
  if (next) {
    return {
      title: `${version(next)} did not go live`,
      detail: `${capital(next.error ?? "unknown error")}. ${live ? `Version ${version(live)} was not touched and is still serving.` : "Nothing is live. The log below shows why."}`,
    };
  }
  if (live) return { title: `${slug} is live`, detail: `Version ${version(live)}${live.commit_message ? `, “${live.commit_message}”` : ""}` };
  return { title: `${slug} is not running`, detail: "Deploy it to bring it back." };
}
