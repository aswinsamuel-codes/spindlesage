import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError, type AgentResult, type Anomaly, type Approval, type Me } from "../api";
import { App, parseRoute } from "../App";
import { LineChart } from "../components/LineChart";
import { RecommendationPanel } from "../components/RecommendationPanel";
import { deviationText, featureLabel, fmtMeasure, fmtRelative, powerKw, tempRise } from "../format";
import { SessionProvider } from "../session";
import { ApprovalsView } from "../views/Approvals";
import { MachineView } from "../views/MachineDetail";
import { Overview } from "../views/Overview";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("ApiClient", () => {
  it("sends the API key and JSON body", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(200, { status: "approved" }));
    const client = new ApiClient("ss_test", "/base", fetchImpl);
    await client.decide("a1", "approve", "looks right");
    const [url, init] = fetchImpl.mock.calls[0];
    expect(url).toBe("/base/approvals/a1/approve");
    expect(init.method).toBe("POST");
    expect(init.headers["X-API-Key"]).toBe("ss_test");
    expect(JSON.parse(init.body)).toEqual({ note: "looks right" });
  });

  it("surfaces the API's error detail", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(403, { detail: "Four-eyes rule" }));
    const error = await new ApiClient("k", "", fetchImpl).machines().catch((e) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(403);
    expect(error.message).toBe("Four-eyes rule");
  });

  it("joins validation errors", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValue(jsonResponse(422, { detail: [{ msg: "bad a" }, { msg: "bad b" }] }));
    const error = await new ApiClient("k", "", fetchImpl).machines().catch((e) => e);
    expect(error.message).toBe("bad a; bad b");
  });
});

describe("format", () => {
  const reading = { process_temperature_k: 310, air_temperature_k: 300, torque_nm: 40, rotational_speed_rpm: 1500 };

  it("derives the same signals as the agent", () => {
    expect(tempRise(reading)).toBe(10);
    expect(powerKw(reading)).toBeCloseTo((40 * 1500 * 2 * Math.PI) / 60 / 1000, 6);
  });

  it("labels features", () => {
    expect(featureLabel("temp_rise_k")).toBe("Temperature rise over ambient");
    expect(featureLabel("torque_nm_log_rolling_std")).toBe("Torque variability");
  });

  it("describes a deviation in the agent's words", () => {
    expect(deviationText({ exceedance_band_widths: 10.41, direction: "above" })).toBe(
      "above its healthy range by 10.4 times that range's width",
    );
  });

  it("never rounds a small value to zero", () => {
    expect(fmtMeasure(0.0042, 1)).toBe("0.004");
    expect(fmtMeasure(0, 1)).toBe("0.0");
    expect(fmtMeasure(1499.6, 0)).toBe("1,500");
  });

  it("formats relative times", () => {
    const now = new Date("2026-01-01T00:00:00Z");
    expect(fmtRelative("2026-01-01T08:00:00Z", now)).toBe("in 8 h");
    expect(fmtRelative("2025-12-31T23:30:00Z", now)).toBe("30 min ago");
  });
});

describe("routing", () => {
  it("parses hash routes", () => {
    expect(parseRoute("#/")).toEqual({ name: "overview" });
    expect(parseRoute("#/machines/cnc-sim-01")).toEqual({ name: "machine", id: "cnc-sim-01" });
    expect(parseRoute("#/recommendations/abc")).toEqual({ name: "recommendation", id: "abc" });
    expect(parseRoute("#/approvals")).toEqual({ name: "approvals" });
    expect(parseRoute("#/nowhere")).toEqual({ name: "overview" });
  });
});

const VIEWER: Me = { user_id: "vera", role: "viewer", permissions: ["read"] };
const LEAD: Me = {
  user_id: "carol",
  role: "maintenance_lead",
  permissions: ["read", "request_recommendation", "decide_approval", "complete_action", "read_audit"],
};

function fakeClient(overrides: Partial<Record<keyof ApiClient, unknown>>): ApiClient {
  const base = {
    me: vi.fn(),
    machines: vi.fn().mockResolvedValue([]),
    status: vi.fn(),
    approvals: vi.fn().mockResolvedValue([]),
    leakAlerts: vi.fn().mockResolvedValue({ alerts: [], cameras: [] }),
    acousticProviders: vi.fn().mockResolvedValue([]),
    phoneAlerts: vi.fn().mockResolvedValue({ enabled: false, channel: "telegram", queued: 0, held: 0, failed: 0, failing: false, last_sent_utc: null, last_error: null }),
  };
  return { ...base, ...overrides } as unknown as ApiClient;
}

describe("sign-in", () => {
  it("rejects a bad key with a clear message", async () => {
    const client = fakeClient({ me: vi.fn().mockRejectedValue(new ApiError(401, "Missing or invalid API key")) });
    render(<App makeClient={() => client} />);
    await userEvent.type(screen.getByLabelText("API key"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That API key was not accepted.");
  });

  it("shows navigation by role", async () => {
    const client = fakeClient({ me: vi.fn().mockResolvedValue(VIEWER) });
    render(<App makeClient={() => client} />);
    await userEvent.type(screen.getByLabelText("API key"), "ss_viewer");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText(/vera/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Approvals" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Audit trail" })).not.toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("simulated");
  });
});

function approval(overrides: Partial<Approval>): Approval {
  return {
    id: "ap-1",
    recommendation_id: "rec-1",
    machine_id: "cnc-sim-01",
    action_index: 0,
    action_type: "inspect",
    urgency: "immediate",
    description: "Inspect coolant flow",
    evidence_ids: ["ANO-1"],
    status: "pending",
    requested_by: "alice",
    created_utc: "2026-11-21T09:00:00+00:00",
    expires_utc: "2026-11-21T17:00:00+00:00",
    decided_by: null,
    decided_utc: null,
    decision_note: null,
    completed_by: null,
    completed_utc: null,
    completion_note: null,
    ...overrides,
  };
}

function renderApprovals(me: Me, items: Approval[], decide = vi.fn()) {
  const client = fakeClient({ approvals: vi.fn().mockResolvedValue(items), decide });
  render(
    <SessionProvider client={client} me={me} onSignOut={() => {}}>
      <ApprovalsView />
    </SessionProvider>,
  );
  return decide;
}

describe("approvals", () => {
  it("lets a lead approve someone else's request", async () => {
    const decide = renderApprovals(LEAD, [approval({})], vi.fn().mockResolvedValue({}));
    await userEvent.type(await screen.findByLabelText(/Note/), "Inspect at shift change");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(decide).toHaveBeenCalledWith("ap-1", "approve", "Inspect at shift change"));
  });

  it("applies the four-eyes rule in the UI", async () => {
    renderApprovals(LEAD, [approval({ requested_by: "carol" })]);
    expect(await screen.findByText(/four-eyes rule/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("gives viewers no decision buttons", async () => {
    renderApprovals(VIEWER, [approval({})]);
    expect(await screen.findByText("Inspect coolant flow")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.getByText(/Only maintenance leads can approve/)).toBeInTheDocument();
  });

  it("shows the API's refusal", async () => {
    const decide = vi.fn().mockRejectedValue(new ApiError(409, "A rejection needs a note explaining why"));
    renderApprovals(LEAD, [approval({})], decide);
    await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("needs a note");
  });
});

const ANOMALY: Anomaly = {
  alarm: true,
  detector_alarm: true,
  speed: { status: "ok", alarm: false, deviation_percent: 0.4, reason: "measured spindle speed is 0.4% above the commanded 1500 rpm" },
  score: 10.41,
  threshold: 0.02,
  consecutive_exceedances: 12,
  top_features: [{ feature: "temp_rise_k", exceedance_band_widths: 10.41, direction: "above" }],
  samples: 60,
};
const MACHINE = {
  machine_id: "cnc-sim-01",
  name: "Mill 1",
  model: "Sim",
  location: "Cell A",
  product_type: "M",
  readings_buffered: 0,
  last_reading_utc: null,
  pending_approvals: 1,
};
const STATUS = { machine_id: "cnc-sim-01", latest_reading: null, anomaly: ANOMALY, pending_approvals: 1 };

describe("anomaly wording", () => {
  const sentence = "Temperature rise over ambient is above its healthy range by 10.4 times that range's width";

  it("is plain on the overview", async () => {
    const client = fakeClient({
      machines: vi.fn().mockResolvedValue([MACHINE]),
      status: vi.fn().mockResolvedValue(STATUS),
    });
    const { container } = render(
      <SessionProvider client={client} me={VIEWER} onSignOut={() => {}}>
        <Overview />
      </SessionProvider>,
    );
    await screen.findByText("Mill 1");
    expect(container).toHaveTextContent(`${sentence}.`);
    expect(container).toHaveTextContent("1 machine ·");
    expect(container).not.toHaveTextContent("band widths");
  });

  it("is plain on the machine page", async () => {
    const client = fakeClient({
      machine: vi.fn().mockResolvedValue({ ...MACHINE, maintenance_history: [] }),
      status: vi.fn().mockResolvedValue(STATUS),
      telemetry: vi.fn().mockResolvedValue({ readings: [] }),
      recommendations: vi.fn().mockResolvedValue([]),
    });
    const { container } = render(
      <SessionProvider client={client} me={VIEWER} onSignOut={() => {}}>
        <MachineView machineId="cnc-sim-01" />
      </SessionProvider>,
    );
    await screen.findByRole("heading", { name: "Mill 1" });
    expect(container).toHaveTextContent(sentence);
    expect(container).not.toHaveTextContent("band widths");
  });
});

function agentResult(): AgentResult {
  const item = (evidence_id: string, content: Record<string, unknown>) => ({
    evidence_id,
    kind: "test",
    title: `Title ${evidence_id}`,
    content,
    source: "test source",
  });
  return {
    created_utc: "2026-11-21T09:00:00+00:00",
    machine_id: "cnc-sim-01",
    engine: "rules",
    primary_engine: "rules",
    fallback_reason: null,
    approval_status: "pending_approval",
    recommendation: {
      machine_id: "cnc-sim-01",
      risk_level: "high",
      summary: "Summary",
      findings: [{ statement: "Too hot.", evidence_ids: ["ANO-1"] }],
      actions: [{ action_type: "inspect", description: "Inspect", urgency: "immediate", evidence_ids: ["DOC-1"] }],
      uncertainties: [],
    },
    guard: { passed: true, claims: 2, uncited_claims: 0, unknown_citations: 0, issues: [] },
    evidence: {
      machine_id: "cnc-sim-01",
      mode: "full",
      as_of: "2026-11-21T09:00:00+00:00",
      items: [
        item("ANO-1", { ...ANOMALY, brand_new_key: { inner_note: "still visible" } }),
        item("TEL-2", { torque_nm: { min: 38.123, mean: 40, max: 42.456, change: 1.234 } }),
        item("VAL-1", {
          ok: false,
          issues: [{ rule: "outside_envelope", severity: "warning", message: "torque too high" }],
        }),
        item("PRED-1", { latest_failure_probability: 0.034, model: { sha256: "abc123" } }),
        item("DOC-1", { chunk_id: "manual#1", text: "Lock out <b>first</b>." }),
      ],
    },
  };
}

function evidenceItem(id: string): HTMLElement {
  return screen.getByText(`Title ${id}`).closest("li")!;
}

describe("recommendation evidence", () => {
  it("opens the cited evidence, and reopens it after the list was closed", async () => {
    // jsdom does not implement scrollIntoView.
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    render(<RecommendationPanel result={agentResult()} approvals={[]} />);
    const list = screen.getByText("Evidence (5 items)").closest("details")!;
    expect(list.open).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "ANO-1" }));
    expect(list.open).toBe(true);
    list.open = false;
    await userEvent.click(screen.getByRole("button", { name: "DOC-1" }));
    expect(list.open).toBe(true);
    expect(scrollIntoView).toHaveBeenCalledTimes(2);
  });

  it("shows object content with labels and units, including unknown keys", () => {
    render(<RecommendationPanel result={agentResult()} approvals={[]} />);
    const readable = (id: string) => evidenceItem(id).querySelector("dl")!;
    expect(readable("ANO-1")).toHaveTextContent("Alarm activeYes");
    expect(readable("ANO-1")).toHaveTextContent(
      "Temperature rise over ambient is above its healthy range by 10.4 times that range's width",
    );
    expect(readable("ANO-1")).toHaveTextContent("Brand new keyInner notestill visible");
    expect(readable("TEL-2")).toHaveTextContent(
      "Torquelowest 38.1 Nm · average 40.0 Nm · highest 42.5 Nm · change +1.2 Nm",
    );
    expect(readable("VAL-1")).toHaveTextContent("Checks passedNo");
    expect(readable("VAL-1")).toHaveTextContent("Warning: torque too highRuleoutside_envelope");
    expect(readable("PRED-1")).toHaveTextContent("Failure probability, latest reading3.4%");
    expect(readable("PRED-1")).toHaveTextContent("abc123");
  });

  it("keeps the exact payload under Raw data", () => {
    const result = agentResult();
    render(<RecommendationPanel result={result} approvals={[]} />);
    for (const { evidence_id, content } of result.evidence.items) {
      const raw = evidenceItem(evidence_id).querySelector("details")!;
      expect(raw.open).toBe(false);
      expect(raw.querySelector("summary")).toHaveTextContent("Raw data");
      expect(JSON.parse(raw.querySelector("pre")!.textContent!)).toEqual(content);
    }
  });

  it("shows text evidence as plain text, not HTML", () => {
    render(<RecommendationPanel result={agentResult()} approvals={[]} />);
    expect(screen.getByText("Lock out <b>first</b>.")).toBeInTheDocument();
    expect(evidenceItem("DOC-1").querySelector("b")).toBeNull();
  });
});

describe("next step after a recommendation", () => {
  it("links to Approvals while actions are pending", () => {
    const { rerender } = render(<RecommendationPanel result={agentResult()} approvals={[approval({})]} />);
    expect(screen.getByText("1 action is waiting for a maintenance lead's approval.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Go to Approvals/ })).toHaveAttribute("href", "#/approvals");
    rerender(
      <RecommendationPanel result={agentResult()} approvals={[approval({}), approval({ id: "ap-2", action_index: 1 })]} />,
    );
    expect(screen.getByText("2 actions are waiting for a maintenance lead's approval.")).toBeInTheDocument();
  });

  it("says nothing when no action is pending", () => {
    render(<RecommendationPanel result={agentResult()} approvals={[approval({ status: "approved" })]} />);
    expect(screen.queryByText(/waiting for a maintenance lead/)).not.toBeInTheDocument();
  });
});

describe("LineChart", () => {
  it("labels the latest value and handles empty data", () => {
    const points = [
      { t: new Date("2026-01-01T10:00:00Z"), v: 10 },
      { t: new Date("2026-01-01T10:30:00Z"), v: 12.34 },
    ];
    const { rerender } = render(<LineChart title="Temperature rise" unit="K" points={points} />);
    expect(screen.getByRole("img", { name: "Temperature rise" })).toBeInTheDocument();
    expect(screen.getByText("12.3")).toBeInTheDocument();
    rerender(<LineChart title="Torque" unit="Nm" points={[]} />);
    expect(screen.getByText("No readings yet.")).toBeInTheDocument();
  });
});
