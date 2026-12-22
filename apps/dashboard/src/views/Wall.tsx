import { useAlarm } from "../alarm";
import type { Camera, Machine, MachineStatus } from "../api";
import { AlertMessage, NOT_LIVE_VIDEO, describeCamera, isRinging, openAlerts, useLeaks } from "../components/LeakAlerts";
import { PhoneAlertFailure, usePhoneAlerts } from "../components/PhoneAlerts";
import { AlarmBadge, Badge, ExperimentalBadge } from "../components/StatusBadge";
import { fmtClock, sentence } from "../format";
import { usePolling, useSession, useStale } from "../session";

interface Row {
  machine: Machine;
  status: MachineStatus;
}

function CameraStatus({ camera }: { camera: Camera | undefined }) {
  if (!camera)
    return (
      <div>
        <Badge tone="neutral" label="No leak camera" />
        <p>Leaks are not watched here.</p>
      </div>
    );
  const { tone, label, text } = describeCamera(camera);
  return (
    <div>
      <Badge tone={tone} label={`Camera: ${label}`} />
      <p>{text}</p>
      {camera.simulated && <p>{NOT_LIVE_VIDEO}.</p>}
    </div>
  );
}

function MachineStatusText({ status }: { status: MachineStatus }) {
  const { anomaly, latest_reading: reading } = status;
  return (
    <div>
      <AlarmBadge anomaly={anomaly} />
      {anomaly?.speed.alarm && <p>{sentence(anomaly.speed.reason)}</p>}
      <p className="secondary">{reading ? `Last reading ${fmtClock(reading.timestamp)}` : "No readings yet"}</p>
    </div>
  );
}

/** One screen on the wall, read from a distance. It shows status only: nothing can be decided here. */
export function WallView() {
  const { client } = useSession();
  const leaks = useLeaks();
  // Polled apart from the leaks, so a fault here cannot hide an emergency or a blind camera.
  const cell = usePolling<Row[]>(
    async () => {
      const machines = await client.machines();
      const statuses = await Promise.all(machines.map((m) => client.status(m.machine_id)));
      return machines.map((machine, i) => ({ machine, status: statuses[i] }));
    },
    "wall",
    5000,
  );
  const cellLost = useStale(cell.updatedAt);
  const phone = usePhoneAlerts();
  const { sound, test } = useAlarm(isRinging(leaks.data), true);

  const cameras = leaks.data?.cameras ?? [];
  const names = new Map(cell.data?.map((r) => [r.machine.machine_id, r.machine.name]));
  const ids = [...new Set([...names.keys(), ...cameras.map((c) => c.machine_id)])];

  return (
    <div className="wall">
      {leaks.lost && (
        <div className="wall-lost" role="alert">
          <strong>▲ CONNECTION LOST, not showing live alerts</strong>
          <p>
            {leaks.updatedAt !== null && `Last live at ${fmtClock(new Date(leaks.updatedAt))}. `}
            Check the machines in person.
          </p>
        </div>
      )}
      <main>
        <h1 className="sr-only">Wall screen</h1>
        <div className="row wall-bar">
          <a href="#/">← Leave wall screen</a>
          {sound === "blocked" && <Badge tone="warning" label="Sound is off" />}
          {sound === "on" && <Badge tone="good" label="Sound is on" />}
          <button onClick={test}>{sound === "on" ? "Test sound" : "Turn sound on"}</button>
        </div>
        {phone.data && !phone.error && <PhoneAlertFailure status={phone.data} />}
        {phone.error && <p className="error">! Phone alert status is unknown.</p>}
        {openAlerts(leaks.data).map((a) => (
          <section
            key={a.id}
            className={`card alert${a.severity === "emergency" ? " wall-emergency" : ""}`}
            aria-label={`Leak alert at ${a.machine_id}`}
          >
            <AlertMessage alert={a} />
            <p className="secondary">
              First seen {fmtClock(a.created_utc)} · SpindleSage has not stopped the machine
              {leaks.lost && " · last known, may have changed"}
            </p>
          </section>
        ))}
        {!leaks.lost && !leaks.data && <p>Loading…</p>}
        {!leaks.lost && leaks.data && (
          <>
            {cellLost && (
              <p className="error" role="alert">
                ! Machine status is not live, so it is hidden.
              </p>
            )}
            <div className="grid">
              {ids.map((id) => {
                const status = cellLost ? undefined : cell.data?.find((r) => r.machine.machine_id === id)?.status;
                return (
                  <article key={id} className={`card${status?.anomaly?.alarm ? " alert" : ""}`}>
                    <div>
                      <h2>{names.get(id) ?? id}</h2>
                      <p className="secondary mono">{id}</p>
                    </div>
                    {status ? <MachineStatusText status={status} /> : <Badge tone="warning" label="Status unknown" />}
                    <CameraStatus camera={cameras.find((c) => c.machine_id === id)} />
                  </article>
                );
              })}
            </div>
          </>
        )}
        {leaks.data && (
          <div className="row secondary">
            <ExperimentalBadge /> Leak alerts: {leaks.data.notice}
          </div>
        )}
      </main>
    </div>
  );
}
