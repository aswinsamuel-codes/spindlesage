import type { Anomaly, SpeedStatus } from "../api";
import { SPEED_LABELS } from "../format";

// Status is never shown by colour alone: every badge has an icon and a label.

export type Tone = "good" | "warning" | "serious" | "critical" | "neutral";

const ICONS: Record<Tone, string> = {
  good: "✓",
  warning: "!",
  serious: "!",
  critical: "▲",
  neutral: "•",
};

export function Badge({ tone, label, title }: { tone: Tone; label: string; title?: string }) {
  const color = tone === "neutral" ? "var(--ink-muted)" : `var(--${tone})`;
  return (
    <span className="badge" title={title}>
      <span aria-hidden="true" style={{ color, fontSize: 11, lineHeight: 1 }}>
        {ICONS[tone]}
      </span>
      <span>{label}</span>
    </span>
  );
}

/** "Normal" only when both the detector and the speed check have looked and found nothing. */
export function AlarmBadge({ anomaly }: { anomaly: Anomaly | null }) {
  if (!anomaly) return <Badge tone="neutral" label="No data" />;
  const speed = SPEED_LABELS[anomaly.speed.status];
  if (anomaly.alarm) return <Badge tone="critical" label={anomaly.detector_alarm ? "Anomaly alarm" : speed} />;
  if (anomaly.speed.status === "ok") return <Badge tone="good" label="Normal" />;
  return <Badge tone="neutral" label={`No alarm · ${speed.charAt(0).toLowerCase()}${speed.slice(1)}`} />;
}

const SPEED_TONES: Partial<Record<SpeedStatus, Tone>> = {
  ok: "good",
  drift: "critical",
  not_reached: "critical",
  not_assessed: "warning",
};

export function SpeedBadge({ status }: { status: SpeedStatus }) {
  return <Badge tone={SPEED_TONES[status] ?? "neutral"} label={SPEED_LABELS[status]} />;
}

export function ExperimentalBadge() {
  return <Badge tone="warning" label="Experimental" />;
}

const RISK: Record<string, [Tone, string]> = {
  high: ["critical", "High risk"],
  medium: ["serious", "Medium risk"],
  low: ["good", "Low risk"],
  unknown: ["warning", "Risk unknown"],
};

export function RiskBadge({ level }: { level: string }) {
  const [tone, label] = RISK[level] ?? ["neutral", level];
  return <Badge tone={tone} label={label} />;
}

const APPROVAL: Record<string, [Tone, string]> = {
  pending: ["warning", "Pending approval"],
  approved: ["good", "Approved"],
  rejected: ["neutral", "Rejected"],
  expired: ["neutral", "Expired"],
  completed: ["good", "Completed"],
};

export function ApprovalBadge({ status }: { status: string }) {
  const [tone, label] = APPROVAL[status] ?? ["neutral", status];
  return <Badge tone={tone} label={label} />;
}

const URGENCY: Record<string, [Tone, string]> = {
  immediate: ["critical", "Immediate"],
  next_stop: ["serious", "Next stop"],
  routine: ["neutral", "Routine"],
};

export function UrgencyBadge({ urgency }: { urgency: string }) {
  const [tone, label] = URGENCY[urgency] ?? ["neutral", urgency];
  return <Badge tone={tone} label={label} />;
}
