import { useEffect, useRef, useState } from "react";
import { useAlarm } from "../alarm";
import { ApiError, type Camera, type CameraState, type LeakAlert, type LeakOverview } from "../api";
import { fmtClock, fmtDateTime } from "../format";
import { usePolling, useSession, useStale } from "../session";
import { ExperimentalBadge, type Tone } from "./StatusBadge";

export const NOT_LIVE_VIDEO = "Simulated or recorded video, not live";

interface CameraText {
  tone: Tone;
  label: string;
  text: string;
}

const NOT_WATCHED = "Leaks are NOT being watched here.";
const CAMERA: Record<CameraState, CameraText> = {
  learning: {
    tone: "neutral",
    label: "Learning the floor",
    text: "Leaks are not watched until the dry floor is learned.",
  },
  clear: { tone: "good", label: "Watching", text: "" }, // see describeCamera
  changed: { tone: "warning", label: "Watching, something changed", text: "Something on the floor looks different." },
  alert: { tone: "critical", label: "Leak reported", text: "The camera has reported a possible leak." },
  view_blocked: {
    tone: "critical",
    label: "View blocked, not watching",
    text: `${NOT_WATCHED} Uncover the lens or restore the lights. If the floor is dry, restart the watcher.`,
  },
  no_video: {
    tone: "critical",
    label: "No video, not watching",
    text: `${NOT_WATCHED} Check the camera and its connection.`,
  },
  offline: {
    tone: "critical",
    label: "Offline, not watching",
    text: `${NOT_WATCHED} The watcher has stopped reporting; check that it is running.`,
  },
};

export function describeCamera(camera: Camera): CameraText {
  const view = CAMERA[camera.state];
  if (camera.state !== "clear") return view;
  const learned = camera.learned_utc ? ` at ${fmtClock(camera.learned_utc)}` : " (time not reported)";
  return { ...view, text: `No change since the floor was learned${learned}.` };
}

/** Emergencies first. */
export const openAlerts = (data: LeakOverview | null) =>
  (data?.alerts ?? [])
    .filter((a) => a.status === "open")
    .sort((a, b) => Number(b.severity === "emergency") - Number(a.severity === "emergency"));

export const isRinging = (data: LeakOverview | null) => openAlerts(data)[0]?.severity === "emergency";

export function useLeaks() {
  const { client } = useSession();
  const poll = usePolling<LeakOverview>(() => client.leakAlerts(), "leaks", 5000);
  return { ...poll, lost: useStale(poll.updatedAt) };
}

/** The part that is read out. Keep out anything that changes between polls, or it is read out again. */
export function AlertMessage({ alert }: { alert: LeakAlert }) {
  const emergency = alert.severity === "emergency";
  return (
    <div role="alert" className="alert-message">
      <h2>
        {emergency ? "▲ Emergency: possible leak at " : "! Check the floor at "}
        <a href={`#/machines/${encodeURIComponent(alert.machine_id)}`}>{alert.machine_id}</a>
      </h2>
      {alert.simulated && <strong>{NOT_LIVE_VIDEO}</strong>}
      <p>
        {emergency
          ? "The camera sees a patch on the floor that is spreading. Send someone now and follow the site's spill procedure."
          : "Something has stayed on the floor for a while. It is not spreading."}
      </p>
    </div>
  );
}

const PICTURES = [
  ["latest", "Latest picture"],
  ["first", "First picture"],
] as const;

/** Only mounted for roles that may open the pictures. */
function LeakPicture({ alert }: { alert: LeakAlert }) {
  const { client } = useSession();
  const [which, setWhich] = useState<"latest" | "first">("latest");
  const [picture, setPicture] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // The first picture never changes, so an update does not need to load it again.
  const version = which === "latest" ? alert.updated_utc : "";

  useEffect(() => {
    let current = true;
    client.leakSnapshot(alert.id, which).then(
      (r) => {
        if (!current) return;
        setPicture(r.jpeg);
        setProblem(null);
      },
      (e: Error) => {
        if (!current) return;
        const missing = e instanceof ApiError && e.status === 404;
        setPicture(null);
        setProblem(missing ? "There is no picture, or it has been deleted." : `The picture cannot be loaded: ${e.message}`);
      },
    );
    return () => {
      current = false;
    };
  }, [client, alert.id, which, version]);

  const choose = (id: "latest" | "first") => {
    if (id === which) return;
    setPicture(null);
    setProblem(null);
    setWhich(id);
  };

  return (
    <div style={{ display: "grid", gap: 6, flex: "0 1 320px", alignContent: "start" }}>
      <div className="tabs" role="group" aria-label="Which picture">
        {PICTURES.map(([id, label]) => (
          <button key={id} aria-pressed={which === id} onClick={() => choose(id)}>
            {label}
          </button>
        ))}
      </div>
      {picture && (
        <img
          src={`data:image/jpeg;base64,${picture}`}
          alt={`${which === "latest" ? "Latest" : "First"} camera picture of the watched floor`}
          style={{ width: "100%", borderRadius: 6 }}
        />
      )}
      {problem && <p className="secondary small">{problem}</p>}
    </div>
  );
}

function Alert({ alert, notice, onDone }: { alert: LeakAlert; notice: string; onDone: () => void }) {
  const { client, can } = useSession();
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const emergency = alert.severity === "emergency";
  const acknowledge = () =>
    client.acknowledgeLeak(alert.id, note).then(onDone, (e: Error) => setError(e.message));

  return (
    <section
      className="card alert"
      aria-label={`Leak alert at ${alert.machine_id}`}
      style={{ borderWidth: emergency ? 3 : 1 }}
    >
      <div className="spread">
        <div style={{ display: "grid", gap: 6, flex: "1 1 320px" }}>
          <AlertMessage alert={alert} />
          <p className="secondary small">
            First seen {fmtDateTime(alert.created_utc)} · covers {alert.area_percent}% of the watched area · SpindleSage
            has not stopped the machine
          </p>
          <div className="row small secondary">
            <ExperimentalBadge /> {notice}
          </div>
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
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
        </div>
        {can("complete_action") ? (
          <LeakPicture alert={alert} />
        ) : (
          <p className="secondary small">
            Only technicians and maintenance leads can open the camera pictures, because they can show people.
          </p>
        )}
      </div>
    </section>
  );
}

function CameraRow({ camera, onRetired }: { camera: Camera; onRetired: () => void }) {
  const { client, can } = useSession();
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const { tone, label, text } = describeCamera(camera);

  useEffect(() => {
    if (asking) cancel.current?.focus();
  }, [asking]);

  const retire = () =>
    client.retireCamera(camera.machine_id).then(onRetired, (e: Error) => {
      setAsking(false);
      setError(e.message);
      onRetired(); // someone else may have retired it already
    });

  return (
    <li className="small">
      <div className="row">
        <span className={tone === "critical" ? "error" : "secondary"} style={{ flex: "1 1 24em" }}>
          <strong>
            {tone === "critical" && "! "}Camera at {camera.machine_id}: {label}.
          </strong>{" "}
          {text}
          {camera.simulated && ` ${NOT_LIVE_VIDEO}.`}
        </span>
        {can("manage_alerts") && !asking && (
          <button onClick={() => setAsking(true)} aria-label={`Retire camera at ${camera.machine_id}`}>
            Retire camera
          </button>
        )}
      </div>
      {asking && (
        <div className="next-step" role="group" aria-label={`Retire camera at ${camera.machine_id}?`}>
          <p style={{ margin: "0 0 8px" }}>
            Leaks at {camera.machine_id} will no longer be watched until the watcher reports again. A watcher that is
            still running brings the camera back.
          </p>
          <div className="row">
            <button className="danger" onClick={retire}>
              Retire, stop watching for leaks
            </button>
            <button ref={cancel} onClick={() => setAsking(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}

/** Shown above every page, so an emergency is seen wherever the user is. */
export function LeakAlerts() {
  const { data, error, reload, lost } = useLeaks();
  const ringing = isRinging(data);
  const { sound, test } = useAlarm(ringing);

  return (
    <>
      {(lost || error) && (
        <p className="error" role="alert">
          {lost ? "Connection lost. Leak alerts and cameras are not live." : `Leak alerts cannot be loaded: ${error}`}
        </p>
      )}
      {ringing && sound === "blocked" && (
        <div className="row next-step">
          <strong>The browser is blocking the alarm sound.</strong>
          <button onClick={test}>Turn sound on</button>
        </div>
      )}
      {data && openAlerts(data).map((a) => <Alert key={a.id} alert={a} notice={data.notice} onDone={reload} />)}
      {/* Without a live answer, an old "no change" must not stay on the screen. */}
      {data && !lost && !error && data.cameras.length > 0 && (
        <section aria-label="Leak cameras" style={{ display: "grid", gap: 6 }}>
          <div className="row small secondary">
            <strong>Leak cameras</strong> <ExperimentalBadge /> {data.notice}
          </div>
          <ul className="plain">
            {data.cameras.map((c) => (
              <CameraRow key={c.machine_id} camera={c} onRetired={reload} />
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
