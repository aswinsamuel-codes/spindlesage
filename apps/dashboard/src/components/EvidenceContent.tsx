import { SPEED_LABELS, deviationText, featureLabel, fmtMeasure, fmtTimestamp, humanize, plural } from "../format";

// Readable view of evidence content (shapes: intelligence/agent/tools.py).
// Keys without a label here are still shown, with a label derived from the
// key, and the exact payload is always available under "Raw data".

interface Field {
  label: string;
  unit?: string;
  digits?: number;
  /** Stored as a 0-1 fraction, shown as a percentage. */
  percent?: boolean;
}

type Obj = Record<string, unknown>;

const RANGE_WIDTHS = "× healthy range width";

const FIELDS: Record<string, Field> = {
  timestamp: { label: "Time" },
  product_type: { label: "Product type" },
  air_temperature_k: { label: "Air temperature", unit: "K", digits: 1 },
  process_temperature_k: { label: "Process temperature", unit: "K", digits: 1 },
  rotational_speed_rpm: { label: "Spindle speed", unit: "rpm", digits: 0 },
  commanded_speed_rpm: { label: "Commanded speed", unit: "rpm", digits: 0 },
  torque_nm: { label: "Torque", unit: "Nm", digits: 1 },
  tool_wear_min: { label: "Tool wear", unit: "min", digits: 0 },
  temp_rise_k: { label: "Temperature rise over ambient", unit: "K", digits: 1 },
  mech_power_w: { label: "Cutting power", unit: "W", digits: 0 },
  temp_rise_k_change: { label: "Change in temperature rise", unit: "K", digits: 1 },
  mech_power_w_change: { label: "Change in cutting power", unit: "W", digits: 0 },
  min: { label: "lowest" },
  mean: { label: "average" },
  max: { label: "highest" },
  change: { label: "change" },
  ok: { label: "Checks passed" },
  issues: { label: "Issues found" },
  machine_id: { label: "Machine" },
  alarm: { label: "Alarm active" },
  detector_alarm: { label: "Alarm from the anomaly detector" },
  speed: { label: "Spindle speed check" },
  status: { label: "Result" },
  deviation_percent: { label: "Difference from commanded speed", unit: "%", digits: 1 },
  score: { label: "Anomaly score", unit: RANGE_WIDTHS, digits: 2 },
  threshold: { label: "Alarm threshold", unit: RANGE_WIDTHS, digits: 2 },
  consecutive_exceedances: { label: "Consecutive readings over threshold" },
  top_features: { label: "Signals outside healthy range" },
  samples: { label: "Readings checked" },
  latest_failure_probability: { label: "Failure probability, latest reading", percent: true },
  max_failure_probability_in_window: { label: "Failure probability, highest in window", percent: true },
  sha256: { label: "Dataset checksum (SHA-256)" },
  seed: { label: "Random seed" },
  spindle_max_rpm: { label: "Maximum spindle speed", unit: "rpm", digits: 0 },
  record_id: { label: "Record" },
  kind: { label: "Type of work" },
  chunk_id: { label: "Manual section" },
  retrieval_query: { label: "Search used" },
  bm25_score: { label: "Search match score (BM25)", digits: 1 },
};

const isObject = (value: unknown): value is Obj =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function fieldFor(key: string): Field {
  if (Object.hasOwn(FIELDS, key)) return FIELDS[key];
  const words = humanize(key);
  return { label: words.charAt(0).toUpperCase() + words.slice(1) };
}

function scalarText(value: unknown, field: Field, key: string): string {
  if (value === null || value === undefined || value === "") return "Not recorded";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") {
    if (field.percent) return `${fmtMeasure(value * 100, 1)}%`;
    const sign = /(^|_)change$/.test(key) && value > 0 ? "+" : "";
    return `${sign}${fmtMeasure(value, field.digits)}${field.unit ? ` ${field.unit}` : ""}`;
  }
  if (key === "status" && Object.hasOwn(SPEED_LABELS, String(value))) return SPEED_LABELS[String(value)];
  if (key === "timestamp") return fmtTimestamp(String(value));
  return String(value);
}

/** One anomaly-monitor signal or validation issue as a sentence, plus any keys the sentence does not cover. */
function ListItem({ item }: { item: unknown }) {
  if (!isObject(item)) return <Value name="" value={item} field={{ label: "" }} />;

  let sentence: string | null = null;
  let rest: Obj = item;
  const { feature, exceedance_band_widths: widths, direction, message, severity, ...others } = item;
  if (typeof feature === "string" && typeof widths === "number" && (direction === "above" || direction === "below")) {
    sentence = `${featureLabel(feature)} is ${deviationText({ exceedance_band_widths: widths, direction })}`;
    rest = { ...others, ...(message !== undefined && { message }), ...(severity !== undefined && { severity }) };
  } else if (typeof message === "string" && typeof severity === "string") {
    sentence = `${severity.charAt(0).toUpperCase()}${severity.slice(1)}: ${message}`;
    rest = {
      ...others,
      ...(feature !== undefined && { feature }),
      ...(widths !== undefined && { exceedance_band_widths: widths }),
      ...(direction !== undefined && { direction }),
    };
  }
  return (
    <>
      {sentence}
      {Object.keys(rest).length > 0 && <KeyValues content={rest} />}
    </>
  );
}

function Value({ name, value, field }: { name: string; value: unknown; field: Field }) {
  if (Array.isArray(value)) {
    if (value.length === 0) return <>None</>;
    return (
      <ul>
        {value.map((item, i) => (
          <li key={i}>
            <ListItem item={item} />
          </li>
        ))}
      </ul>
    );
  }
  if (isObject(value)) {
    const entries = Object.entries(value);
    if (entries.length === 0) return <>None</>;
    // A small group of numbers (lowest, average, ...) reads best on one line, in the parent's unit.
    if (entries.every(([, v]) => typeof v === "number")) {
      return (
        <>
          {entries
            .map(([k, v]) => {
              const own = fieldFor(k);
              return `${own.label} ${scalarText(v, { ...own, digits: own.digits ?? field.digits, unit: own.unit ?? field.unit }, k)}`;
            })
            .join(" · ")}
        </>
      );
    }
    return <KeyValues content={value} />;
  }
  return <>{scalarText(value, field, name)}</>;
}

function KeyValues({ content }: { content: Obj }) {
  return (
    <dl className="kv evidence num">
      {Object.entries(content).map(([key, value]) => {
        const field = fieldFor(key);
        return (
          <div key={key}>
            <dt>{field.label}</dt>
            <dd>
              <Value name={key} value={value} field={field} />
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

export function EvidenceContent({ content }: { content: Obj }) {
  // The signals explain the detector, not a speed alarm. Evidence from v0.1 has no detector_alarm.
  const { top_features: _, ...withoutSignals } = content;
  const shown = "detector_alarm" in content && content.detector_alarm !== true ? withoutSignals : content;
  const { text, ...rest } = shown;
  const isText = typeof text === "string";
  const fields = isText ? rest : shown;
  return (
    <>
      {isText && <p style={{ whiteSpace: "pre-wrap", margin: "6px 0" }}>{text}</p>}
      {Object.keys(fields).length > 0 && (
        <div className={isText ? "small" : undefined}>
          <KeyValues content={fields} />
        </div>
      )}
      <details className="small" style={{ marginTop: 8 }}>
        <summary className="secondary">Raw data</summary>
        <pre className="mono raw">{JSON.stringify(content, null, 2)}</pre>
      </details>
    </>
  );
}

/** Next step after a recommendation: who has to act, and where. */
export function PendingApprovalNote({ count }: { count: number }) {
  if (count === 0) return null;
  return (
    <p className="next-step">
      <strong>
        {plural(count, "action")} {count === 1 ? "is" : "are"} waiting for a maintenance lead's approval.
      </strong>{" "}
      <a href="#/approvals">Go to Approvals →</a>
    </p>
  );
}
