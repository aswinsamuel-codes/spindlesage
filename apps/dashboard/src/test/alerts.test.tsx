import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiClient, LeakAlert, Me } from "../api";
import { encodeWav, toBase64 } from "../audio";
import { LeakAlerts } from "../components/LeakAlerts";
import { SoundCheck } from "../components/SoundCheck";
import { SessionProvider } from "../session";

vi.mock("../audio", async (original) => ({
  ...(await original<typeof import("../audio")>()),
  toWav: vi.fn().mockResolvedValue(new Uint8Array([1, 2, 3])),
}));

const TECH: Me = {
  user_id: "alice",
  role: "technician",
  permissions: ["read", "request_recommendation", "complete_action"],
};

const show = (client: object, ui: React.ReactNode, me = TECH) =>
  render(
    <SessionProvider client={client as ApiClient} me={me} onSignOut={() => {}}>
      {ui}
    </SessionProvider>,
  );

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:x");
  URL.revokeObjectURL = vi.fn();
});

describe("audio encoding", () => {
  it("writes a 16-bit mono WAV and clips loud samples", () => {
    const wav = encodeWav(new Float32Array([0, 2, -2]));
    const view = new DataView(wav.buffer);
    expect(String.fromCharCode(...wav.slice(0, 4))).toBe("RIFF");
    expect(view.getUint32(24, true)).toBe(16000);
    expect([0, 1, 2].map((i) => view.getInt16(44 + i * 2, true))).toEqual([0, 32767, -32767]);
    expect(atob(toBase64(wav)).length).toBe(wav.length);
  });
});

const MEASURED = {
  duration_s: 2,
  sample_rate_hz: 16000,
  level_dbfs: -20,
  crest_factor: 6.2,
  kurtosis: 12,
  spectral_centroid_hz: 900,
  strongest_tones: [{ frequency_hz: 120, level_db: -20 }],
  warnings: [],
};

describe("SoundCheck", () => {
  const providers = [
    { id: "claude", label: "Claude", unavailable: null },
    { id: "openai", label: "OpenAI or compatible", unavailable: "Set OPENAI_API_KEY on the server" },
  ];

  it("defaults to free measurements and warns before sending anything to an AI", async () => {
    const analyseSound = vi.fn().mockResolvedValue({
      model: "m",
      measurements: MEASURED,
      reference: null,
      spectrogram: "AA==",
      error: null,
      assessment: {
        assessment: "possible_anomaly",
        confidence: "low",
        summary: "Repeated knocks.",
        observations: [],
        possible_causes: ["Loose part"],
        suggested_checks: [],
        limitations: [],
      },
    });
    show({ acousticProviders: vi.fn().mockResolvedValue(providers), analyseSound }, <SoundCheck machineId="m1" />);
    expect(screen.getByRole("button", { name: "Analyse sound" })).toBeDisabled();
    expect(await screen.findByRole("option", { name: /OpenAI.*not set up/ })).toBeDisabled();

    const file = new File(["x"], "a.wav", { type: "audio/wav" });
    await userEvent.upload(screen.getAllByLabelText(/choose a file/)[0], file);
    await userEvent.click(screen.getByRole("button", { name: "Analyse sound" }));
    expect(analyseSound).toHaveBeenLastCalledWith("m1", "AQID", null, "none");

    await userEvent.selectOptions(screen.getByLabelText("Analyse with"), "claude");
    expect(screen.getByText(/are sent to Claude/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Analyse sound" }));
    expect(await screen.findByText("Possible anomaly")).toBeInTheDocument();
    expect(screen.getByText(/has not been validated/)).toBeInTheDocument();
  });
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

describe("LeakAlerts", () => {
  const leakSnapshot = vi.fn().mockResolvedValue({ jpeg: "AA==" });

  it("shows an emergency until someone acknowledges it", async () => {
    const leakAlerts = vi
      .fn()
      .mockResolvedValueOnce({ alerts: [LEAK], cameras: [] })
      .mockResolvedValue({ alerts: [{ ...LEAK, status: "acknowledged" }], cameras: [] });
    const acknowledgeLeak = vi.fn().mockResolvedValue({});
    show({ leakAlerts, leakSnapshot, acknowledgeLeak }, <LeakAlerts />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Emergency: possible leak at cnc-sim-01");
    expect(screen.getByText("Simulated or recorded video, not live")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("What did you find?"), "coolant");
    await userEvent.click(screen.getByRole("button", { name: "Someone has checked it" }));
    expect(acknowledgeLeak).toHaveBeenCalledWith("l1", "coolant");
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("says when a camera is not watching, and hides the button from viewers", async () => {
    const cameras = [
      { machine_id: "cnc-sim-02", state: "offline", simulated: false, last_seen_utc: "", state_since_utc: "", learned_utc: null },
    ];
    const leakAlerts = vi.fn().mockResolvedValue({ notice: "Experimental.", alerts: [LEAK], cameras });
    show({ leakAlerts, leakSnapshot }, <LeakAlerts />, { ...TECH, permissions: ["read"] });
    expect(await screen.findByText(/Leaks are NOT being watched/)).toHaveTextContent("Offline, not watching");
    // Viewers may turn the alarm sound on, but may not acknowledge or open pictures.
    for (const name of ["Someone has checked it", "Latest picture", "First picture"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.queryByLabelText("What did you find?")).not.toBeInTheDocument();
  });
});
