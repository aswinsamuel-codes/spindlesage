// Typed client for the SpindleSage REST API (apps/api/app.py).

export type Role = "viewer" | "ingest" | "technician" | "maintenance_lead" | "admin";

export interface Me {
  user_id: string;
  role: Role;
  permissions: string[];
  /** "key": an API key; "sso": a company sign-in session (cookie). */
  auth?: "key" | "sso";
  display_name?: string | null;
  /** Company sign-in only: sent back in X-CSRF-Token on every write. */
  csrf_token?: string;
  session_expires_utc?: string;
}

/** What the sign-in page offers (GET /auth/config, public). */
export interface AuthConfig {
  company_sign_in: boolean;
  provider_name: string | null;
  key_signin_for_people: boolean;
}

export interface Machine {
  machine_id: string;
  name: string;
  model: string;
  product_type: string;
  location: string;
  readings_buffered: number;
  last_reading_utc: string | null;
  pending_approvals: number;
}

export interface MaintenanceRecord {
  record_id: string;
  date: string;
  kind: string;
  component: string;
  description: string;
  outcome: string;
}

export interface MachineDetail extends Machine {
  commissioned: string;
  spindle_max_rpm: number;
  /** Whether the commanded speed includes the operator's override. null: nobody has said. */
  command_includes_override: boolean | null;
  maintenance_history: MaintenanceRecord[];
}

export interface Reading {
  machine_id: string;
  timestamp: string;
  product_type: string;
  air_temperature_k: number;
  process_temperature_k: number;
  rotational_speed_rpm: number;
  torque_nm: number;
  tool_wear_min: number;
  commanded_speed_rpm: number | null;
}

export interface TopFeature {
  feature: string;
  exceedance_band_widths: number;
  direction: "above" | "below";
}

export type SpeedStatus = "ok" | "drift" | "not_reached" | "settling" | "stopped" | "not_assessed";

export interface SpeedCheck {
  status: SpeedStatus;
  alarm: boolean;
  deviation_percent: number | null;
  /** A lower-case phrase without a full stop. */
  reason: string;
}

export interface Anomaly {
  /** The detector or the speed check. */
  alarm: boolean;
  detector_alarm: boolean;
  speed: SpeedCheck;
  score: number;
  threshold: number;
  consecutive_exceedances: number;
  /** Explains the detector only, not a speed alarm. */
  top_features: TopFeature[];
  samples: number;
}

export interface MachineStatus {
  machine_id: string;
  latest_reading: Reading | null;
  anomaly: Anomaly | null;
  pending_approvals: number;
}

export interface Finding {
  statement: string;
  evidence_ids: string[];
}

export interface ProposedAction {
  action_type: string;
  description: string;
  urgency: "routine" | "next_stop" | "immediate";
  evidence_ids: string[];
}

export interface Recommendation {
  machine_id: string;
  risk_level: "low" | "medium" | "high" | "unknown";
  summary: string;
  findings: Finding[];
  actions: ProposedAction[];
  uncertainties: string[];
}

export interface EvidenceItem {
  evidence_id: string;
  kind: string;
  title: string;
  content: Record<string, unknown>;
  source: string;
}

export interface GuardReport {
  passed: boolean;
  claims: number;
  uncited_claims: number;
  unknown_citations: number;
  issues: { code: string; severity: string; message: string }[];
}

export interface AgentResult {
  created_utc: string;
  machine_id: string;
  engine: string;
  primary_engine: string;
  fallback_reason: string | null;
  approval_status: "pending_approval" | "not_required";
  recommendation: Recommendation;
  guard: GuardReport;
  evidence: { machine_id: string; mode: string; as_of: string; items: EvidenceItem[] };
}

export type ApprovalStatus = "pending" | "approved" | "rejected" | "expired" | "completed";

export interface Approval {
  id: string;
  recommendation_id: string;
  machine_id: string;
  action_index: number;
  action_type: string;
  urgency: string;
  description: string;
  evidence_ids: string[];
  status: ApprovalStatus;
  requested_by: string;
  created_utc: string;
  expires_utc: string;
  decided_by: string | null;
  decided_utc: string | null;
  decision_note: string | null;
  completed_by: string | null;
  completed_utc: string | null;
  completion_note: string | null;
}

export interface RecommendationSummary {
  id: string;
  machine_id: string;
  created_utc: string;
  requested_by: string;
  engine: string;
  mode: string;
  risk_level: Recommendation["risk_level"];
  approval_status: string;
  summary: string;
}

export interface StoredRecommendation extends Omit<RecommendationSummary, "summary"> {
  payload: AgentResult;
  approvals: Approval[];
}

export interface CreatedRecommendation extends AgentResult {
  recommendation_id: string;
  approvals: Approval[];
}

export interface AuditEvent {
  seq: number;
  ts_utc: string;
  actor: string;
  actor_role: string;
  action: string;
  subject_type: string;
  subject_id: string;
  details: Record<string, unknown>;
  hash: string;
}

export interface ChainCheck {
  ok: boolean;
  records: number;
  first_broken_seq: number | null;
  reason: string | null;
}

export interface Health {
  status: string;
  version: string;
  engine: string;
  data_nature: string;
  demo_scenario: string | null;
  machine_control: string;
}

export interface Measurements {
  duration_s: number;
  sample_rate_hz: number;
  level_dbfs: number;
  crest_factor: number;
  kurtosis: number;
  spectral_centroid_hz: number;
  strongest_tones: { frequency_hz: number; level_db: number }[];
  warnings: string[];
}

export interface AcousticProvider {
  id: string;
  label: string;
  unavailable: string | null;
}

export interface AcousticResult {
  notice: string;
  model: string | null;
  measurements: Measurements;
  reference: Measurements | null;
  spectrogram: string;
  assessment: {
    assessment: "no_clear_anomaly" | "possible_anomaly" | "inconclusive";
    confidence: string;
    summary: string;
    observations: { statement: string; measurements: string[] }[];
    possible_causes: string[];
    suggested_checks: string[];
    limitations: string[];
  } | null;
  usage: { served_model: string | null; input_tokens: number | null; output_tokens: number | null } | null;
  error: string | null;
}

export interface LeakAlert {
  id: string;
  machine_id: string;
  created_utc: string;
  updated_utc: string;
  severity: "emergency" | "warning";
  area_percent: number;
  seconds_visible: number;
  simulated: boolean;
  status: "open" | "acknowledged";
  acknowledged_by: string | null;
  acknowledged_utc: string | null;
  note: string | null;
}

export type CameraState = "learning" | "clear" | "changed" | "alert" | "view_blocked" | "no_video" | "offline";

export interface Camera {
  machine_id: string;
  state: CameraState;
  simulated: boolean;
  last_seen_utc: string;
  state_since_utc: string;
  /** When the watcher learned the dry floor. */
  learned_utc: string | null;
}

export interface LeakOverview {
  notice: string;
  alerts: LeakAlert[];
  cameras: Camera[];
}

export type PhoneAlertError =
  | "token_refused"
  | "chat_refused"
  | "rate_limited"
  | "unreachable"
  | "server_error"
  | "unexpected_reply"
  | "internal_error";

export interface PhoneAlertStatus {
  enabled: boolean;
  channel: string;
  queued: number;
  held: number;
  failed: number;
  failing: boolean;
  last_sent_utc: string | null;
  last_error: PhoneAlertError | null;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/** Give up on a read that hangs, so polling recovers when the network does. */
const READ_TIMEOUT_MS = 10_000;

const API_BASE: string = import.meta.env.VITE_API_BASE ?? (import.meta.env.DEV ? "/api" : "");

/** Where the browser goes to sign in with the company account (the server runs the flow). */
export const companySignInUrl = (base: string = API_BASE) => `${base}/auth/login`;

export async function fetchAuthConfig(
  base: string = API_BASE,
  fetchImpl: typeof fetch = (...args) => fetch(...args),
): Promise<AuthConfig> {
  const response = await fetchImpl(`${base}/auth/config`, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
  if (!response.ok) throw new ApiError(response.status, response.statusText);
  return (await response.json()) as AuthConfig;
}

/**
 * With an API key, every request carries it in X-API-Key. Without one (apiKey null), the
 * browser sends the company sign-in session cookie, which the page cannot read, and every
 * write carries the CSRF token that /me returned.
 */
export class ApiClient {
  private csrfToken: string | null = null;
  /** Called when the API answers 401 after sign-in: the key was revoked or the session ended. */
  onUnauthorized: (() => void) | null = null;

  constructor(
    private apiKey: string | null,
    private base: string = API_BASE,
    private fetchImpl: typeof fetch = (...args) => fetch(...args),
  ) {}

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = body === undefined ? {} : { "Content-Type": "application/json" };
    if (this.apiKey) headers["X-API-Key"] = this.apiKey;
    else if (method !== "GET" && this.csrfToken) headers["X-CSRF-Token"] = this.csrfToken;
    const response = await this.fetchImpl(`${this.base}${path}`, {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: method === "GET" ? AbortSignal.timeout(READ_TIMEOUT_MS) : undefined,
    });
    if (response.status === 401) this.onUnauthorized?.();
    if (!response.ok) {
      let detail = response.statusText;
      try {
        const payload = await response.json();
        if (typeof payload.detail === "string") detail = payload.detail;
        else if (Array.isArray(payload.detail)) detail = payload.detail.map((d: { msg: string }) => d.msg).join("; ");
      } catch {
        // Body was not JSON; keep the status text.
      }
      throw new ApiError(response.status, detail);
    }
    return (await response.json()) as T;
  }

  health = () => this.request<Health>("GET", "/health");
  me = async () => {
    const me = await this.request<Me>("GET", "/me");
    if (!this.apiKey) this.csrfToken = me.csrf_token ?? null;
    return me;
  };
  /** Whether the browser holds a live company sign-in session (never a 401). */
  hasSession = () => this.request<{ signed_in: boolean }>("GET", "/auth/session");
  /** Ends a company sign-in session on the server. */
  signOut = () => this.request<{ signed_out: boolean }>("POST", "/auth/logout");
  machines = () => this.request<Machine[]>("GET", "/machines");
  machine = (id: string) => this.request<MachineDetail>("GET", `/machines/${encodeURIComponent(id)}`);
  status = (id: string) => this.request<MachineStatus>("GET", `/machines/${encodeURIComponent(id)}/status`);
  telemetry = (id: string, limit = 240) =>
    this.request<{ readings: Reading[] }>("GET", `/machines/${encodeURIComponent(id)}/telemetry?limit=${limit}`);
  recommend = (id: string, mode: "full" | "sensor_only") =>
    this.request<CreatedRecommendation>("POST", `/machines/${encodeURIComponent(id)}/recommendations`, { mode });
  recommendations = (machineId?: string, limit = 10) =>
    this.request<RecommendationSummary[]>(
      "GET",
      `/recommendations?limit=${limit}${machineId ? `&machine_id=${encodeURIComponent(machineId)}` : ""}`,
    );
  recommendation = (id: string) => this.request<StoredRecommendation>("GET", `/recommendations/${encodeURIComponent(id)}`);
  approvals = (status?: ApprovalStatus) =>
    this.request<Approval[]>("GET", `/approvals${status ? `?status=${status}` : ""}`);
  decide = (id: string, verb: "approve" | "reject" | "complete", note?: string) =>
    this.request<Approval>("POST", `/approvals/${encodeURIComponent(id)}/${verb}`, { note: note || null });
  acousticProviders = () => this.request<AcousticProvider[]>("GET", "/acoustic/providers");
  analyseSound = (id: string, recording: string, reference: string | null, provider: string) =>
    this.request<AcousticResult>("POST", `/machines/${encodeURIComponent(id)}/acoustic`, {
      recording,
      reference,
      provider,
    });
  leakAlerts = () => this.request<LeakOverview>("GET", "/leak-alerts");
  leakSnapshot = (id: string, which: "latest" | "first") =>
    this.request<{ jpeg: string }>("GET", `/leak-alerts/${encodeURIComponent(id)}/snapshot?which=${which}`);
  acknowledgeLeak = (id: string, note: string) =>
    this.request<LeakAlert>("POST", `/leak-alerts/${encodeURIComponent(id)}/acknowledge`, { note: note || null });
  retireCamera = (machineId: string) =>
    this.request<{ ok: boolean }>("POST", `/machines/${encodeURIComponent(machineId)}/camera/retire`);
  phoneAlerts = () => this.request<PhoneAlertStatus>("GET", "/notifications/status");
  testPhoneAlert = () => this.request<{ status: string }>("POST", "/notifications/test");
  /** Newest first. */
  audit = (limit = 200) => this.request<AuditEvent[]>("GET", `/audit?limit=${limit}&order=desc`);
  verifyAudit = () => this.request<ChainCheck>("GET", "/audit/verify");
}
