import { useEffect, useRef, useState } from "react";
import type { AcousticProvider, AcousticResult, Measurements } from "../api";
import { MAX_SECONDS, record, toBase64, toWav } from "../audio";
import { humanize } from "../format";
import { useSession } from "../session";
import { Badge, ExperimentalBadge } from "./StatusBadge";

interface Clip {
  base64: string;
  url: string;
}

const VERDICT = {
  no_clear_anomaly: ["neutral", "No clear anomaly heard"],
  possible_anomaly: ["warning", "Possible anomaly"],
  inconclusive: ["neutral", "Inconclusive"],
} as const;

function ClipPicker({ label, clip, onClip }: { label: string; clip: Clip | null; onClip: (c: Clip | null) => void }) {
  const [state, setState] = useState<"idle" | "starting" | "recording" | "reading">("idle");
  const [error, setError] = useState<string | null>(null);
  const stop = useRef<() => void>(() => {});
  useEffect(() => () => stop.current(), []);

  const load = async (get: () => Promise<Blob>) => {
    setError(null);
    try {
      const source = await get();
      setState("reading");
      const wav = await toWav(source);
      if (clip) URL.revokeObjectURL(clip.url);
      onClip({ base64: toBase64(wav), url: URL.createObjectURL(new Blob([wav], { type: "audio/wav" })) });
    } catch (err) {
      const denied = err instanceof DOMException && err.name === "NotAllowedError";
      setError(denied ? "The browser blocked the microphone." : err instanceof Error ? err.message : String(err));
    } finally {
      setState("idle");
    }
  };

  const startRecording = () => {
    setState("starting");
    const stopped = new Promise<void>((resolve) => (stop.current = resolve));
    void load(() => record(stopped, () => setState("recording")));
  };

  return (
    <div role="group" aria-label={label} style={{ display: "grid", gap: 8 }}>
      <h3>{label}</h3>
      <div className="row">
        {state === "recording" ? (
          <button className="danger" onClick={() => stop.current()}>
            ■ Stop recording
          </button>
        ) : (
          <button onClick={startRecording} disabled={state !== "idle"}>
            Record {MAX_SECONDS} s
          </button>
        )}
        <label>
          <span className="small secondary">or choose a file </span>
          <input
            type="file"
            accept="audio/*"
            disabled={state !== "idle"}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void load(async () => file);
              e.target.value = "";
            }}
          />
        </label>
      </div>
      {clip && (
        <div className="row">
          <audio controls src={clip.url} aria-label={`Play ${label.toLowerCase()}`} />
          <a href={clip.url} download={`${label.toLowerCase().replaceAll(" ", "-")}.wav`}>
            Save WAV
          </a>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

function MeasurementTable({ now, reference }: { now: Measurements; reference: Measurements | null }) {
  const rows: [string, (m: Measurements) => string][] = [
    ["Loudness", (m) => `${m.level_dbfs} dBFS`],
    ["Crest factor (higher with knocks)", (m) => String(m.crest_factor)],
    ["Kurtosis (higher with knocks)", (m) => String(m.kurtosis)],
    ["Average pitch (spectral centroid)", (m) => `${m.spectral_centroid_hz} Hz`],
    ["Strongest tones", (m) => m.strongest_tones.map((t) => `${t.frequency_hz} Hz`).join(", ") || "none"],
  ];
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Measurement</th>
            <th>This recording</th>
            {reference && <th>Healthy reference</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map(([name, show]) => (
            <tr key={name}>
              <td>{name}</td>
              <td>{show(now)}</td>
              {reference && <td>{show(reference)}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div>
      <h3>{title}</h3>
      <ul>
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

export function SoundCheck({ machineId }: { machineId: string }) {
  const { client } = useSession();
  const [clip, setClip] = useState<Clip | null>(null);
  const [reference, setReference] = useState<Clip | null>(null);
  const [providers, setProviders] = useState<AcousticProvider[]>([]);
  const [provider, setProvider] = useState("none");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AcousticResult | null>(null);

  useEffect(() => {
    client.acousticProviders().then(setProviders, () => setProviders([]));
  }, [client]);

  const chosen = providers.find((p) => p.id === provider);
  const analyse = async () => {
    if (!clip) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await client.analyseSound(machineId, clip.base64, reference?.base64 ?? null, provider));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const verdict = result?.assessment && VERDICT[result.assessment.assessment];
  return (
    <section className="card" aria-labelledby="sound-heading" style={{ display: "grid", gap: 12 }}>
      <div>
        <div className="row">
          <h2 id="sound-heading">Sound check</h2>
          <ExperimentalBadge />
        </div>
        <p className="secondary small" style={{ margin: 0 }}>
          Record the machine from the same spot each time. A healthy recording to compare with makes the result much
          more useful. Recordings are not stored, so save the ones you want to keep.
        </p>
      </div>
      <div className="grid">
        <ClipPicker label="Machine sound" clip={clip} onClip={setClip} />
        <ClipPicker label="Healthy reference" clip={reference} onClip={setReference} />
      </div>
      <div className="row">
        <label htmlFor="sound-provider">Analyse with</label>
        <select id="sound-provider" value={provider} onChange={(e) => setProvider(e.target.value)}>
          <option value="none">Measurements only (free)</option>
          {providers.map((p) => (
            <option key={p.id} value={p.id} disabled={p.unavailable !== null}>
              {p.label}
              {p.unavailable ? " (not set up)" : ""}
            </option>
          ))}
        </select>
        <button className="primary" onClick={analyse} disabled={!clip || busy}>
          {busy ? "Analysing…" : "Analyse sound"}
        </button>
      </div>
      {chosen && (
        <p className="next-step small">
          The measurements, a picture of the sound and the machine model are sent to {chosen.label}, which may charge
          for it. The audio itself is not sent.
        </p>
      )}
      {providers
        .filter((p) => p.unavailable)
        .map((p) => (
          <p key={p.id} className="muted small" style={{ margin: 0 }}>
            {p.unavailable?.startsWith(p.label) ? p.unavailable : `${p.label}: ${p.unavailable}`}
          </p>
        ))}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <div role="status" style={{ display: "grid", gap: 12 }}>
          <p className="secondary small" style={{ margin: 0 }}>
            {result.notice}
          </p>
          {result.error && <p className="error">No AI assessment: {result.error}. The measurements are below.</p>}
          {result.assessment && verdict && (
            <>
              <div className="row">
                <Badge tone={verdict[0]} label={verdict[1]} />
                <span className="muted small">
                  {humanize(result.assessment.confidence)} confidence · {result.model}
                </span>
              </div>
              <p style={{ margin: 0 }}>{result.assessment.summary}</p>
              <List title="What it noticed" items={result.assessment.observations.map((o) => o.statement)} />
              <List title="Possible causes to check" items={result.assessment.possible_causes} />
              <List title="Suggested checks" items={result.assessment.suggested_checks} />
              <List title="Limits" items={result.assessment.limitations} />
              <p className="muted small" style={{ margin: 0 }}>
                An AI opinion that has not been validated on real machines. It opens no action; a person must check.
              </p>
            </>
          )}
          {result.usage && (
            <p className="muted small" style={{ margin: 0 }}>
              AI usage: {result.usage.input_tokens ?? "unknown"} tokens in, {result.usage.output_tokens ?? "unknown"} out
              {result.usage.served_model && ` (${result.usage.served_model})`}
            </p>
          )}
          {result.measurements.warnings.map((w) => (
            <p key={w} className="next-step small">
              {w}
            </p>
          ))}
          <MeasurementTable now={result.measurements} reference={result.reference} />
          <figure style={{ margin: 0 }}>
            <img
              src={`data:image/png;base64,${result.spectrogram}`}
              alt="Spectrogram of the machine sound"
              style={{ width: "100%", height: 180, borderRadius: 6 }}
            />
            <figcaption className="muted small">
              Time runs left to right, 0 to {result.measurements.sample_rate_hz / 2000} kHz from bottom to top. Brighter
              is louder.
            </figcaption>
          </figure>
        </div>
      )}
    </section>
  );
}
