export type Status = "queued" | "building" | "checking" | "live" | "retired" | "failed" | "superseded";

export interface Deployment {
  id: number;
  kind: "deploy" | "rollback";
  trigger: string;
  status: Status;
  commit_sha: string | null;
  commit_message: string | null;
  source_id: number | null;
  error: string | null;
  attempt: number;
  created_at: string;
  started_at: string | null;
  built_at: string | null;
  live_at: string | null;
  finished_at: string | null;
  image_kept: boolean;
}

export interface App {
  id: number;
  slug: string;
  repo_url: string;
  branch: string;
  port: number;
  health_path: string;
  env_names?: string[];
  deployments: Deployment[];
}

export interface State {
  admin: boolean;
  apps: App[];
  repos: string[];
}

export async function call<T = unknown>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => null);
  if (!r.ok) {
    const detail = data?.detail;
    // Validation errors arrive as a list; name the field so the message says what to fix.
    throw new Error(
      typeof detail === "string" ? detail
        : Array.isArray(detail) ? `Check ${detail[0].loc.at(-1)}: ${detail[0].msg}`
        : `The server answered ${r.status}. Try again in a moment`,
    );
  }
  return data as T;
}

export const isActive = (d?: Deployment) => !!d && ["queued", "building", "checking"].includes(d.status);
export const version = (d: Deployment) => d.commit_sha?.slice(0, 7) ?? `#${d.id}`;

export function duration(from: string | null, to: string | null): string | null {
  if (!from) return null;
  const s = Math.max(0, ((to ? Date.parse(to) : Date.now()) - Date.parse(from)) / 1000);
  if (s < 10) return `${s.toFixed(1)}s`;
  if (s < 90) return `${Math.round(s)}s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 129600) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} days`;
}
