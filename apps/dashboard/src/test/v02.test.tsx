// v0.2 dashboard behaviour: audit order, sound alarm, wall screen, speed check, phone alerts,
// camera retirement, leak pictures and wording.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiClient,
  ApiError,
  type Anomaly,
  type AuditEvent,
  type Camera,
  type LeakAlert,
  type LeakOverview,
  type Me,
  type PhoneAlertStatus,
} from "../api";
import { App } from "../App";
import { EvidenceContent } from "../components/EvidenceContent";
import { LeakAlerts } from "../components/LeakAlerts";
import { PhoneAlerts } from "../components/PhoneAlerts";
import { SoundCheck } from "../components/SoundCheck";
import { SessionProvider } from "../session";
import { AuditView } from "../views/Audit";
import { MachineView } from "../views/MachineDetail";
import { Overview } from "../views/Overview";
import { WallView } from "../views/Wall";
import indexHtml from "../../index.html?raw";
import favicon from "../../public/favicon.svg?raw";

vi.mock("../audio", async (original) => ({
  ...(await original<typeof import("../audio")>()),
  toWav: vi.fn().mockResolvedValue(new Uint8Array([1, 2, 3])),
}));

const VIEWER: Me = { user_id: "vera", role: "viewer", permissions: ["read"] };
const TECH: Me = { user_id: "alice", role: "technician", permissions: ["read", "request_recommendation", "complete_action"] };
const LEAD: Me = {
  user_id: "carol",
  role: "maintenance_lead",
  permissions: ["read", "request_recommendation", "decide_approval", "complete_action", "read_audit", "manage_alerts"],
};
const NOTICE = "Experimental. Not validated on real machines. Not a safety device.";

const show = (client: object, ui: React.ReactNode, me = TECH) =>
  render(
    <SessionProvider client={client as ApiClient} me={me} onSignOut={() => {}}>
      {ui}
    </SessionProvider>,
  );

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const camera = (over: Partial<Camera>): Camera => ({
  machine_id: "cnc-sim-01",
  state: "clear",
  simulated: false,
  last_seen_utc: "2026-12-01T00:00:00Z",
  state_since_utc: "2026-12-01T00:00:00Z",
  learned_utc: null,
  ...over,
});

const LEAK: LeakAlert = {
  id: "l1",
  machine_id: "cnc-sim-01",
  created_utc: "2026-12-01T00:00:00Z",
  updated_utc: "2026-12-01T00:00:00Z",
  severity: "emergency",
  area_percent: 3,
  seconds_visible: 12,
  simulated: true,
  status: "open",
  acknowledged_by: null,
  acknowledged_utc: null,
  note: null,
};
const overview = (over: Partial<LeakOverview> = {}): LeakOverview => ({ notice: NOTICE, alerts: [], cameras: [], ...over });

const PHONE_OFF: PhoneAlertStatus = {
  enabled: false,
  channel: "telegram",
  queued: 0,
  held: 0,
  failed: 0,
  failing: false,
  last_sent_utc: null,
  last_error: null,
};

/** One fake audio context for the whole file: the alarm module keeps the first one it makes. */
const audio = {
  state: "running" as AudioContextState,
  currentTime: 0,
  destination: {},
  beeps: 0,
  resume: vi.fn(() => new Promise<void>(() => {})), // blocked: stays pending, as in a browser
  createOscillator() {
    audio.beeps += 1;
    return { frequency: { value: 0 }, connect() {}, start() {}, stop() {} };
  },
};
const beeps = () => audio.beeps / 3;

beforeEach(() => {
  audio.state = "running";
  audio.beeps = 0;
  vi.stubGlobal(
    "AudioContext",
    vi.fn(function () {
      return audio;
    }),
  );
  URL.createObjectURL = vi.fn(() => "blob:x");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const tick = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

describe("audit trail", () => {
  it("asks the API for the newest events first and shows them first", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(json(200, []));
    await new ApiClient("k", "", fetchImpl).audit(500);
    expect(fetchImpl.mock.calls[0][0]).toBe("/audit?limit=500&order=desc");

    const events: AuditEvent[] = Array.from({ length: 500 }, (_, i) => ({
      seq: 600 - i,
      ts_utc: "2026-12-01T00:00:00Z",
      actor: "a",
      actor_role: "viewer",
      action: "x",
      subject_type: "s",
      subject_id: "id",
      details: {},
      hash: "h".repeat(64),
    }));
    show(
      { audit: vi.fn().mockResolvedValue(events), verifyAudit: vi.fn().mockResolvedValue({ ok: true, records: 600 }) },
      <AuditView />,
      LEAD,
    );
    await screen.findByText("Chain intact · 600 records");
    expect(screen.getAllByRole("row")[1].querySelector("td")).toHaveTextContent("600");
  });
});

describe("page files", () => {
  it("links a local favicon", () => {
    expect(indexHtml).toContain('<link rel="icon" type="image/svg+xml" href="/favicon.svg" />');
    expect(favicon).toMatch(/^<svg /);
  });
});

describe("emergency sound", () => {
  it("beeps at 0, 10 and 20 s, and stops once someone has checked", async () => {
    vi.useFakeTimers();
    const leakAlerts = vi.fn().mockResolvedValue(overview({ alerts: [LEAK] }));
    const acknowledgeLeak = vi.fn().mockResolvedValue({});
    show({ leakAlerts, acknowledgeLeak, leakSnapshot: vi.fn().mockResolvedValue({ jpeg: "AA==" }) }, <LeakAlerts />);
    await tick(0);
    expect(beeps()).toBe(1);
    await tick(10_000);
    expect(beeps()).toBe(2);
    await tick(10_000);
    expect(beeps()).toBe(3);

    leakAlerts.mockResolvedValue(overview({ alerts: [{ ...LEAK, status: "acknowledged" }] }));
    fireEvent.click(screen.getByRole("button", { name: "Someone has checked it" }));
    await tick(0);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await tick(60_000);
    expect(beeps()).toBe(3);
  });

  it("offers 'Turn sound on' when the browser blocks sound", async () => {
    vi.useFakeTimers();
    audio.state = "suspended";
    show({ leakAlerts: vi.fn().mockResolvedValue(overview({ alerts: [LEAK] })) }, <LeakAlerts />, VIEWER);
    await tick(0);
    await tick(400);
    expect(beeps()).toBe(0);
    expect(screen.getByText("The browser is blocking the alarm sound.")).toBeInTheDocument();

    audio.state = "running"; // what the click allows
    fireEvent.click(screen.getByRole("button", { name: "Turn sound on" }));
    await tick(0);
    expect(beeps()).toBe(1);
    expect(screen.queryByRole("button", { name: "Turn sound on" })).not.toBeInTheDocument();
  });

  it("does not ring for a warning", async () => {
    vi.useFakeTimers();
    show({ leakAlerts: vi.fn().mockResolvedValue(overview({ alerts: [{ ...LEAK, severity: "warning" }] })) }, <LeakAlerts />, VIEWER);
    await tick(30_000);
    expect(beeps()).toBe(0);
  });
});

describe("leak alerts", () => {
  it("keeps changing details out of the announced region and shows the notice", async () => {
    show({ leakAlerts: vi.fn().mockResolvedValue(overview({ alerts: [LEAK] })) }, <LeakAlerts />, VIEWER);
    const announced = await screen.findByRole("alert");
    expect(announced).toHaveTextContent("Simulated or recorded video, not live");
    expect(announced).not.toHaveTextContent("covers");
    expect(screen.getByText("Experimental")).toBeInTheDocument();
    expect(screen.getByText(NOTICE)).toBeInTheDocument();
  });

  it("never asks viewers' browsers for pictures, and says who can see them", async () => {
    const leakSnapshot = vi.fn();
    show({ leakAlerts: vi.fn().mockResolvedValue(overview({ alerts: [LEAK] })), leakSnapshot }, <LeakAlerts />, VIEWER);
    expect(await screen.findByText(/Only technicians and maintenance leads can open the camera pictures/)).toBeInTheDocument();
    expect(leakSnapshot).not.toHaveBeenCalled();
  });

  it("offers the latest and the first picture, and says when one is gone", async () => {
    const leakSnapshot = vi
      .fn()
      .mockResolvedValueOnce({ jpeg: "AA==" })
      .mockRejectedValueOnce(new ApiError(404, "No picture for this alert"));
    show({ leakAlerts: vi.fn().mockResolvedValue(overview({ alerts: [LEAK] })), leakSnapshot }, <LeakAlerts />);
    expect(await screen.findByAltText("Latest camera picture of the watched floor")).toBeInTheDocument();
    expect(leakSnapshot).toHaveBeenLastCalledWith("l1", "latest");
    await userEvent.click(screen.getByRole("button", { name: "First picture" }));
    expect(leakSnapshot).toHaveBeenLastCalledWith("l1", "first");
    expect(await screen.findByText("There is no picture, or it has been deleted.")).toBeInTheDocument();
  });

  it("says plainly what a camera is doing", async () => {
    const cameras = [
      camera({ machine_id: "a", state: "clear", learned_utc: new Date().toISOString().slice(0, 11) + "14:02:00Z" }),
      camera({ machine_id: "b", state: "view_blocked" }),
      camera({ machine_id: "c", state: "clear", simulated: true }),
    ];
    show({ leakAlerts: vi.fn().mockResolvedValue(overview({ cameras })) }, <LeakAlerts />, VIEWER);
    const list = await screen.findByRole("list");
    expect(list).toHaveTextContent("No change since the floor was learned at 14:02 UTC.");
    expect(list).toHaveTextContent(
      "View blocked, not watching. Leaks are NOT being watched here. Uncover the lens or restore the lights. If the floor is dry, restart the watcher.",
    );
    expect(list).toHaveTextContent("Simulated or recorded video, not live.");
    expect(list).not.toHaveTextContent("looks normal");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("lets a lead retire a camera after saying what that means", async () => {
    const retireCamera = vi.fn().mockResolvedValue({ ok: true });
    show({ leakAlerts: vi.fn().mockResolvedValue(overview({ cameras: [camera({ state: "offline" })] })), retireCamera }, <LeakAlerts />, LEAD);
    await userEvent.click(await screen.findByRole("button", { name: "Retire camera at cnc-sim-01" }));
    expect(screen.getByRole("group", { name: /Retire camera/ })).toHaveTextContent(
      "Leaks at cnc-sim-01 will no longer be watched until the watcher reports again.",
    );
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(retireCamera).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Retire, stop watching for leaks" }));
    expect(retireCamera).toHaveBeenCalledWith("cnc-sim-01");
  });
});

describe("wall screen", () => {
  const machine = { machine_id: "cnc-sim-01", name: "Mill 1", model: "", product_type: "M", location: "", readings_buffered: 1, last_reading_utc: null, pending_approvals: 0 };

  it("says the connection is lost after 15 s without an answer, and hides old 'no change' text", async () => {
    vi.useFakeTimers();
    const leakAlerts = vi.fn().mockResolvedValue(overview({ cameras: [camera({ learned_utc: "2026-12-01T14:02:00Z" })] }));
    const client = {
      leakAlerts,
      machines: vi.fn().mockResolvedValue([machine]),
      status: vi.fn().mockResolvedValue({ machine_id: "cnc-sim-01", latest_reading: null, anomaly: null, pending_approvals: 0 }),
      phoneAlerts: vi.fn().mockResolvedValue(PHONE_OFF),
    };
    show(client, <WallView />, VIEWER);
    await tick(0);
    expect(screen.getByText(/No change since the floor was learned/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Test sound" })).toBeInTheDocument();

    leakAlerts.mockReturnValue(new Promise(() => {})); // the server stops answering
    await tick(14_000);
    expect(screen.queryByText(/CONNECTION LOST/)).not.toBeInTheDocument();
    await tick(1_000);
    expect(screen.getByRole("alert")).toHaveTextContent("CONNECTION LOST, not showing live alerts");
    expect(screen.queryByText(/No change since the floor was learned/)).not.toBeInTheDocument();
    expect(screen.queryByText("Watching")).not.toBeInTheDocument();
  });

  it("shows phone alert failures", async () => {
    const client = {
      leakAlerts: vi.fn().mockResolvedValue(overview()),
      machines: vi.fn().mockResolvedValue([]),
      phoneAlerts: vi.fn().mockResolvedValue({ ...PHONE_OFF, enabled: true, failing: true, failed: 1, last_error: "token_refused" }),
    };
    show(client, <WallView />, VIEWER);
    expect(await screen.findByRole("alert")).toHaveTextContent("Phone alerts are failing. Telegram refused the bot token.");
  });

  it("is linked from the navigation", async () => {
    const client = {
      me: vi.fn().mockResolvedValue(VIEWER),
      machines: vi.fn().mockResolvedValue([]),
      leakAlerts: vi.fn().mockResolvedValue(overview()),
      phoneAlerts: vi.fn().mockResolvedValue(PHONE_OFF),
    };
    render(<App makeClient={() => client as unknown as ApiClient} />);
    await userEvent.type(screen.getByLabelText("API key"), "ss_v");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("link", { name: "Wall screen" })).toHaveAttribute("href", "#/wall");
    expect(screen.getByRole("note")).toHaveTextContent(
      "Research build. Built-in demo data is simulated and models are trained on synthetic data. Not validated on real machines. SpindleSage only recommends; it never controls machines.",
    );
  });
});

const speedAnomaly = (speed: Anomaly["speed"], detector = false): Anomaly => ({
  alarm: detector || speed.alarm,
  detector_alarm: detector,
  speed,
  score: 0.01,
  threshold: 0.02,
  consecutive_exceedances: 0,
  top_features: [{ feature: "torque_nm", exceedance_band_widths: 0.5, direction: "above" }],
  samples: 60,
});
const DRIFT = { status: "drift", alarm: true, deviation_percent: -6.2, reason: "measured spindle speed is 6.2% below the commanded 1500 rpm, a lasting deviation" } as const;
const NOT_ASSESSED = { status: "not_assessed", alarm: false, deviation_percent: null, reason: "the latest reading has no commanded speed" } as const;

describe("speed check", () => {
  const MACHINE = { machine_id: "m1", name: "Mill 1", model: "", product_type: "M", location: "", readings_buffered: 1, last_reading_utc: null, pending_approvals: 0, commissioned: "", spindle_max_rpm: 0, maintenance_history: [], command_includes_override: true };
  const reading = { machine_id: "m1", timestamp: "2026-12-01T00:00:00Z", product_type: "M", air_temperature_k: 300, process_temperature_k: 310, rotational_speed_rpm: 1407, torque_nm: 40, tool_wear_min: 1, commanded_speed_rpm: 1500 };
  const machinePage = (anomaly: Anomaly) =>
    show(
      {
        machine: vi.fn().mockResolvedValue(MACHINE),
        status: vi.fn().mockResolvedValue({ machine_id: "m1", latest_reading: reading, anomaly, pending_approvals: 0 }),
        telemetry: vi.fn().mockResolvedValue({ readings: [reading] }),
        recommendations: vi.fn().mockResolvedValue([]),
      },
      <MachineView machineId="m1" />,
      VIEWER,
    );

  it("explains a speed alarm without the detector's signals", async () => {
    const { container } = machinePage(speedAnomaly(DRIFT));
    const section = (await screen.findByRole("heading", { name: "Spindle speed check" })).closest("section")!;
    expect(section).toHaveTextContent("Speed drift");
    expect(section).toHaveTextContent("Measured spindle speed is 6.2% below the commanded 1500 rpm, a lasting deviation.");
    expect(section).toHaveTextContent("Commanded1,500 rpm");
    expect(section).toHaveTextContent("Difference-6.2%");
    expect(container).not.toHaveTextContent("Torque is above");
    expect(screen.queryByRole("heading", { name: "Anomaly alarm" })).not.toBeInTheDocument();
  });

  it("never makes 'not assessed' look normal", async () => {
    const { container } = machinePage(speedAnomaly(NOT_ASSESSED));
    await screen.findByRole("heading", { name: "Spindle speed check" });
    expect(container).toHaveTextContent("Speed drift is not being checked. The latest reading has no commanded speed.");
    expect(container).not.toHaveTextContent("Normal");
    expect(container).not.toHaveTextContent("Speed OK");
    expect(screen.getAllByText(/speed not checked/i).length).toBeGreaterThan(0);
  });

  it("names a speed alarm on the overview", async () => {
    const { container } = show(
      {
        machines: vi.fn().mockResolvedValue([MACHINE]),
        status: vi.fn().mockResolvedValue({ machine_id: "m1", latest_reading: reading, anomaly: speedAnomaly(DRIFT), pending_approvals: 0 }),
      },
      <Overview />,
      VIEWER,
    );
    await screen.findByText("Mill 1");
    expect(container).toHaveTextContent("Speed drift");
    expect(container).toHaveTextContent("Measured spindle speed is 6.2% below");
    expect(container).not.toHaveTextContent("Torque is above");
  });

  it("shows evidence ANO-1 readably, with signals only for a detector alarm", () => {
    const content = { ...speedAnomaly(DRIFT) } as unknown as Record<string, unknown>;
    const { container, rerender } = render(<EvidenceContent content={content} />);
    const readable = container.querySelector("dl")!;
    expect(readable).toHaveTextContent("ResultSpeed drift");
    expect(readable).toHaveTextContent("Difference from commanded speed-6.2 %");
    expect(readable).not.toHaveTextContent("Signals outside healthy range");
    expect(container.querySelector("pre")).toHaveTextContent("torque_nm"); // still in the raw data
    rerender(<EvidenceContent content={{ ...content, detector_alarm: true }} />);
    expect(container.querySelector("dl")).toHaveTextContent("Torque is above");
  });
});

describe("phone alerts", () => {
  it("shows failures with a plain reason on every page", async () => {
    show(
      { phoneAlerts: vi.fn().mockResolvedValue({ ...PHONE_OFF, enabled: true, failing: true, last_error: "unreachable" }) },
      <PhoneAlerts showStatus={false} />,
      VIEWER,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Phone alerts are failing. The server cannot reach Telegram. Check its internet connection.",
    );
  });

  it("lets a lead send a test, accepted but never called delivered", async () => {
    const testPhoneAlert = vi
      .fn()
      .mockResolvedValueOnce({ status: "queued" })
      .mockRejectedValueOnce(new ApiError(429, "At most 3 test messages in 10 minutes"));
    const status = { ...PHONE_OFF, enabled: true, last_sent_utc: "2026-12-01T10:00:00Z" };
    const { container } = show({ phoneAlerts: vi.fn().mockResolvedValue(status), testPhoneAlert }, <PhoneAlerts showStatus />, LEAD);
    await userEvent.click(await screen.findByRole("button", { name: "Send test message" }));
    expect(await screen.findByRole("status")).toHaveTextContent("accepted for sending");
    await userEvent.click(screen.getByRole("button", { name: "Send test message" }));
    expect(await screen.findByText(/Not sent. At most 3 test messages in 10 minutes. Try again later./)).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/delivered/i);
  });

  it("offers no test to others, or when alerts are off", async () => {
    show({ phoneAlerts: vi.fn().mockResolvedValue({ ...PHONE_OFF, enabled: true }) }, <PhoneAlerts showStatus />, TECH);
    await screen.findByText(/Phone alerts are on/);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    render(
      <SessionProvider client={{ phoneAlerts: vi.fn().mockResolvedValue(PHONE_OFF) } as unknown as ApiClient} me={LEAD} onSignOut={() => {}}>
        <PhoneAlerts showStatus />
      </SessionProvider>,
    );
    await screen.findByText("Phone alerts are off on this server.");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("sound check", () => {
  it("marks it experimental, keeps an off provider unselectable, and shows notice, error and usage", async () => {
    const providers = [{ id: "claude", label: "Claude", unavailable: "Claude is off. To turn it on, add claude to SPINDLESAGE_SOUND_PROVIDERS" }];
    show({ acousticProviders: vi.fn().mockResolvedValue(providers) }, <SoundCheck machineId="m1" />);
    expect(screen.getByText("Experimental")).toBeInTheDocument();
    expect(await screen.findByRole("option", { name: /Claude/ })).toBeDisabled();
    expect(screen.getByText(providers[0].unavailable)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Analyse with")).toHaveValue("none"));
  });

  it("shows the API's notice, a provider error and the AI usage", async () => {
    const MEASURED = { duration_s: 2, sample_rate_hz: 16000, level_dbfs: -20, crest_factor: 6, kurtosis: 3, spectral_centroid_hz: 900, strongest_tones: [], warnings: [] };
    const analyseSound = vi.fn().mockResolvedValue({
      notice: NOTICE,
      model: "m",
      measurements: MEASURED,
      reference: null,
      spectrogram: "AA==",
      assessment: null,
      usage: { served_model: "m-2026", input_tokens: 1200, output_tokens: 40 },
      error: "the reply was cut off",
    });
    show({ acousticProviders: vi.fn().mockResolvedValue([]), analyseSound }, <SoundCheck machineId="m1" />);
    await userEvent.upload(screen.getAllByLabelText(/choose a file/)[0], new File(["x"], "a.wav", { type: "audio/wav" }));
    await userEvent.click(await screen.findByRole("button", { name: "Analyse sound" }));
    const result = await screen.findByRole("status");
    expect(result).toHaveTextContent(NOTICE);
    expect(result).toHaveTextContent("No AI assessment: the reply was cut off.");
    expect(result).toHaveTextContent("AI usage: 1200 tokens in, 40 out (m-2026)");
  });
});
