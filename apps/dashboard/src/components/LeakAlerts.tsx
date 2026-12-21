import { useEffect, useRef, useState } from "react";
import type { CameraState, LeakAlert, LeakOverview } from "../api";
import { fmtDateTime } from "../format";
import { usePolling, useSession } from "../session";

const CAMERA_TEXT: Record<CameraState, string> = {
  learning: "learning the dry floor",
  clear: "watching, floor looks normal",
  changed: "watching, something changed",
  alert: "leak alert",
  view_blocked: "view blocked or camera moved",
  no_video: "no video",
  offline: "offline",
};
const NOT_WATCHING: CameraState[] = ["view_blocked", "no_video", "offline"];

/** Three short beeps. Browsers allow this only after the user has clicked on the page. */
function beep() {
  try {
    const audio = new AudioContext();
    [0, 0.3, 0.6].forEach((at) => {
      const tone = audio.createOscillator();
      tone.frequency.value = 880;
      tone.connect(audio.destination);
      tone.start(audio.currentTime + at);
      tone.stop(audio.currentTime + at + 0.18);
    });
    setTimeout(() => void audio.close(), 1500);
  } catch {
    // No sound available; the banner still shows.
  }
}

function Alert({ alert, onDone }: { alert: LeakAlert; onDone: () => void }) {
  const { client, can } = useSession();
  const [picture, setPicture] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    client.leakSnapshot(alert.id).then(
      (r) => current && setPicture(r.jpeg),
      () => {},
    );
    return () => {
      current = false;
    };
  }, [client, alert.id, alert.updated_utc]);

  const emergency = alert.severity === "emergency";
  const acknowledge = () =>
    client.acknowledgeLeak(alert.id, note).then(onDone, (e: Error) => setError(e.message));

  return (
    <section className="card alert" role="alert" style={{ borderWidth: emergency ? 3 : 1 }}>
      <div className="spread">
        <div style={{ display: "grid", gap: 6, flex: "1 1 320px" }}>
          <h2>
            {emergency ? "▲ Emergency: possible leak at " : "! Check the floor at "}
            <a href={`#/machines/${alert.machine_id}`}>{alert.machine_id}</a>
          </h2>
          {alert.simulated && <strong>Simulated camera, not a real leak</strong>}
          <p style={{ margin: 0 }}>
            {emergency
              ? "The camera sees a patch on the floor that is spreading. Send someone now and follow the site's spill procedure."
              : "Something has stayed on the floor for a while. It is not spreading."}
          </p>
          <p className="secondary small" style={{ margin: 0 }}>
            First seen {fmtDateTime(alert.created_utc)} · covers {alert.area_percent}% of the watched area · SpindleSage
            has not stopped the machine
          </p>
          {can("complete_action") && (
            <div className="row">
              <input
                aria-label="What did you find?"
                placeholder="What did you find?"
                maxLength={2000}
                value={note}
                onChange={(e) => setNote(e.target.value)}
              />
              <button className="primary" onClick={acknowledge}>
                Someone has checked it
              </button>
            </div>
          )}
          {error && <p className="error">{error}</p>}
        </div>
        {picture && (
          <img
            src={`data:image/jpeg;base64,${picture}`}
            alt="Camera picture of the watched floor"
            style={{ maxWidth: 320, width: "100%", borderRadius: 6 }}
          />
        )}
      </div>
    </section>
  );
}

/** Shown above every page, so an emergency is seen wherever the user is. */
export function LeakAlerts() {
  const { client } = useSession();
  const { data, error, reload } = usePolling<LeakOverview>(() => client.leakAlerts(), "leaks", 5000);
  const heard = useRef(new Set<string>());
  const open = data?.alerts.filter((a) => a.status === "open") ?? [];

  useEffect(() => {
    const fresh = open.filter((a) => a.severity === "emergency" && !heard.current.has(a.id));
    fresh.forEach((a) => heard.current.add(a.id));
    if (fresh.length) beep();
  }, [open]);

  return (
    <>
      {error && (
        <p className="error" role="alert">
          Leak alerts cannot be loaded: {error}
        </p>
      )}
      {open.map((a) => (
        <Alert key={a.id} alert={a} onDone={reload} />
      ))}
      {data && data.cameras.length > 0 && (
        <p className="secondary small" style={{ margin: 0 }}>
          {data.cameras.map((c) => (
            <span key={c.machine_id} className={NOT_WATCHING.includes(c.state) ? "error" : ""}>
              {NOT_WATCHING.includes(c.state) && "! Not watching for leaks. "}
              Camera at {c.machine_id}
              {c.simulated && " (simulated)"}: {CAMERA_TEXT[c.state]}.{" "}
            </span>
          ))}
        </p>
      )}
    </>
  );
}
