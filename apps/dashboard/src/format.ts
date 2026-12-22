// Formatting helpers. Times are shown in UTC because simulated telemetry
// carries UTC timestamps and the cell may be in another time zone than the viewer.

const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });
const dateTimeFmt = new Intl.DateTimeFormat("en-GB", {
  day: "2-digit",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  timeZone: "UTC",
});

export const fmtTime = (iso: string | Date) => timeFmt.format(new Date(iso));
export const fmtDateTime = (iso: string | Date) => `${dateTimeFmt.format(new Date(iso))} UTC`;

export function fmtNumber(value: number, digits = 1): string {
  return value.toLocaleString("en-GB", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** Rounds for reading, but never rounds a small non-zero value down to 0. Default: up to 3 decimals. */
export function fmtMeasure(value: number, digits?: number): string {
  if (value !== 0 && Math.abs(value) < 0.5 * 10 ** -(digits ?? 3))
    return value.toLocaleString("en-GB", { maximumSignificantDigits: 1 });
  return digits === undefined
    ? value.toLocaleString("en-GB", { maximumFractionDigits: 3 })
    : fmtNumber(value, digits);
}

/** "14:02 UTC", with the date when it is not today. */
export const fmtClock = (iso: string | Date, now: Date = new Date()) =>
  new Date(iso).toISOString().slice(0, 10) === now.toISOString().slice(0, 10) ? `${fmtTime(iso)} UTC` : fmtDateTime(iso);

/** Turns an API phrase ("the commanded speed is zero") into a sentence. */
export const sentence = (text: string) => `${text.charAt(0).toUpperCase()}${text.slice(1).replace(/\.$/, "")}.`;

/** Like fmtDateTime, but returns text that is not a date unchanged. */
export const fmtTimestamp = (iso: string) => (Number.isNaN(Date.parse(iso)) ? iso : fmtDateTime(iso));

export const plural = (count: number, noun: string) => `${count} ${noun}${count === 1 ? "" : "s"}`;

export function fmtRelative(iso: string, now: Date = new Date()): string {
  const minutes = Math.round((new Date(iso).getTime() - now.getTime()) / 60000);
  const abs = Math.abs(minutes);
  const text = abs < 60 ? `${abs} min` : abs < 48 * 60 ? `${Math.round(abs / 60)} h` : `${Math.round(abs / 1440)} d`;
  return minutes >= 0 ? `in ${text}` : `${text} ago`;
}

export const humanize = (value: string) => value.replace(/_/g, " ");

/** Derived signals shown on the dashboard, matching the agent's definitions. */
export const tempRise = (r: { process_temperature_k: number; air_temperature_k: number }) =>
  r.process_temperature_k - r.air_temperature_k;
export const powerKw = (r: { torque_nm: number; rotational_speed_rpm: number }) =>
  (r.torque_nm * r.rotational_speed_rpm * 2 * Math.PI) / 60 / 1000;

const FEATURE_LABELS: Record<string, string> = {
  air_temperature_k: "Air temperature",
  process_temperature_k: "Process temperature",
  rotational_speed_rpm: "Spindle speed",
  torque_nm: "Torque",
  tool_wear_min: "Tool wear",
  temp_rise_k: "Temperature rise over ambient",
  mech_power_w: "Cutting power",
};

export function featureLabel(feature: string): string {
  if (feature.endsWith("_log_rolling_std")) {
    const sensor = feature.replace("_log_rolling_std", "");
    return `${FEATURE_LABELS[sensor] ?? humanize(sensor)} variability`;
  }
  return FEATURE_LABELS[feature] ?? humanize(feature);
}

/**
 * How far a signal is outside its healthy range. The monitor learns that range
 * (0.1st to 99.9th percentile) from healthy data and reports the distance
 * beyond its nearest edge divided by the range's width.
 */
export function deviationText(f: { exceedance_band_widths: number; direction: "above" | "below" }): string {
  return `${f.direction} its healthy range by ${fmtMeasure(f.exceedance_band_widths, 1)} times that range's width`;
}

export const SPEED_LABELS: Record<string, string> = {
  ok: "Speed OK",
  drift: "Speed drift",
  not_reached: "Commanded speed not reached",
  settling: "Speed settling",
  stopped: "Spindle commanded to stop",
  not_assessed: "Speed not checked",
};
