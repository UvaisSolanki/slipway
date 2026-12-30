import { useEffect, useRef, useState } from "react";

interface Line { id: string; stream: string; line: string }

export function Log({ deployment }: { deployment: number }) {
  const [lines, setLines] = useState<Line[]>([]);
  const [state, setState] = useState<"open" | "lost" | "ended">("open");
  const [following, setFollowing] = useState(true);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setLines([]);
    setState("open");
    setFollowing(true);
    // The browser reconnects by itself and sends the last id it saw, so nothing is lost or repeated.
    const source = new EventSource(`/api/deployments/${deployment}/logs`);
    let batch: Line[] = [];
    let frame = 0;
    source.onopen = () => setState("open");
    source.onerror = () => setState("lost");
    source.onmessage = (e) => {
      batch.push({ id: e.lastEventId, ...JSON.parse(e.data) });
      frame ||= requestAnimationFrame(() => {
        const add = batch;
        batch = [];
        frame = 0;
        setLines((l) => [...l, ...add]);
      });
    };
    source.addEventListener("end", () => {
      source.close();
      setState("ended");
    });
    return () => {
      source.close();
      cancelAnimationFrame(frame);
    };
  }, [deployment]);

  useEffect(() => {
    if (following && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines, following]);

  return (
    <div className="log-wrap">
      <div className="log" ref={box} role="log" aria-label={`Log of deployment ${deployment}`} tabIndex={0}
           onScroll={(e) => {
             const el = e.currentTarget;
             setFollowing(el.scrollHeight - el.scrollTop - el.clientHeight < 24);
           }}>
        {lines.map((l) => <div key={l.id} className={l.stream}>{l.line || " "}</div>)}
        {!lines.length && <div className="build">{state === "ended" ? "This deploy wrote no log." : "Waiting for the first line"}</div>}
        {state === "lost" && <div className="notice">Connection lost. Reconnecting</div>}
      </div>
      {!following && <button className="latest" onClick={() => setFollowing(true)}>Jump to latest</button>}
    </div>
  );
}
