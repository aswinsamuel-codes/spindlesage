import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient, type AuthConfig, type Me } from "../api";
import { App } from "../App";
import { signInErrorFromHash } from "../session";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const COMPANY: AuthConfig = { company_sign_in: true, provider_name: "Contoso", key_signin_for_people: true };
const SSO_LEAD: Me = {
  user_id: "sso:0f1e",
  role: "maintenance_lead",
  permissions: ["read", "decide_approval"],
  auth: "sso",
  display_name: "Carol Lead",
  csrf_token: "csrf-123",
};

function fakeClient(me: () => Promise<Me>) {
  return {
    me: vi.fn(me),
    hasSession: vi.fn().mockResolvedValue({ signed_in: true }),
    signOut: vi.fn().mockResolvedValue({ signed_out: true }),
    machines: vi.fn().mockResolvedValue([]),
    approvals: vi.fn().mockResolvedValue([]),
    leakAlerts: vi.fn().mockResolvedValue({ alerts: [], cameras: [] }),
    acousticProviders: vi.fn().mockResolvedValue([]),
    phoneAlerts: vi.fn().mockResolvedValue({ enabled: false, channel: "telegram", queued: 0, held: 0, failed: 0, failing: false, last_sent_utc: null, last_error: null }),
    onUnauthorized: null,
  } as unknown as ApiClient & { signOut: ReturnType<typeof vi.fn> };
}

afterEach(() => {
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});

describe("ApiClient with a company sign-in session", () => {
  it("sends no key, uses the cookie, and adds the CSRF token to writes only", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, SSO_LEAD))
      .mockImplementation(() => Promise.resolve(jsonResponse(200, {})));
    const client = new ApiClient(null, "", fetchImpl);
    await client.me();
    await client.machines();
    await client.decide("a1", "approve");
    const [, meInit] = fetchImpl.mock.calls[0];
    const [, readInit] = fetchImpl.mock.calls[1];
    const [, writeInit] = fetchImpl.mock.calls[2];
    expect(meInit.headers["X-API-Key"]).toBeUndefined();
    expect(meInit.credentials).toBe("same-origin");
    expect(readInit.headers["X-CSRF-Token"]).toBeUndefined();
    expect(writeInit.headers["X-CSRF-Token"]).toBe("csrf-123");
  });

  it("never sends a CSRF token alongside a key", async () => {
    const fetchImpl = vi.fn(() => Promise.resolve(jsonResponse(200, { ...SSO_LEAD, auth: "key" })));
    const client = new ApiClient("ss_k", "", fetchImpl);
    await client.me();
    await client.decide("a1", "approve");
    expect((fetchImpl.mock.calls[1] as unknown as [string, RequestInit])[1].headers).toEqual({ "Content-Type": "application/json", "X-API-Key": "ss_k" });
  });

  it("reports a 401 so the page can return to sign-in", async () => {
    const client = new ApiClient(null, "", vi.fn().mockResolvedValue(jsonResponse(401, { detail: "ended" })));
    const ended = vi.fn();
    client.onUnauthorized = ended;
    await client.machines().catch(() => undefined);
    expect(ended).toHaveBeenCalledOnce();
  });
});

describe("sign-in page", () => {
  it("offers the company account when the server has one", async () => {
    const client = fakeClient(() => Promise.reject(new Error("no session")));
    render(<App makeClient={() => client} loadAuthConfig={() => Promise.resolve(COMPANY)} />);
    const link = await screen.findByRole("link", { name: "Sign in with Contoso" });
    expect(link.getAttribute("href")).toMatch(/\/auth\/login$/);
    expect(screen.getByLabelText("API key")).toBeInTheDocument();
    expect(screen.getByText("Or use an API key:")).toBeInTheDocument();
  });

  it("says plainly that company sign-in is experimental", async () => {
    const client = fakeClient(() => Promise.reject(new Error("no session")));
    render(<App makeClient={() => client} loadAuthConfig={() => Promise.resolve(COMPANY)} />);
    await screen.findByRole("link", { name: "Sign in with Contoso" });
    expect(screen.getByText(/tested only with a local stand-in provider/)).toBeInTheDocument();
  });

  it("shows no company button when company sign-in is off", async () => {
    const config = vi.fn().mockResolvedValue({ company_sign_in: false, provider_name: null, key_signin_for_people: true });
    const client = fakeClient(() => Promise.reject(new Error("unused")));
    render(<App makeClient={() => client} loadAuthConfig={config} />);
    await waitFor(() => expect(config).toHaveBeenCalled());
    expect(screen.queryByRole("link", { name: /Sign in with/ })).not.toBeInTheDocument();
    expect(client.me).not.toHaveBeenCalled(); // no cookie check without company sign-in
  });

  it("keeps the key form for wall screens when people's keys are off", async () => {
    const client = fakeClient(() => Promise.reject(new Error("no session")));
    render(
      <App makeClient={() => client} loadAuthConfig={() => Promise.resolve({ ...COMPANY, key_signin_for_people: false })} />,
    );
    expect(await screen.findByText("Wall screens: sign in with their viewer key.")).toBeInTheDocument();
  });

  it("explains a refused sign-in and clears it from the address", async () => {
    window.history.replaceState(null, "", "/dashboard/#signin-error=no_access");
    const client = fakeClient(() => Promise.reject(new Error("no session")));
    render(<App makeClient={() => client} loadAuthConfig={() => Promise.resolve(COMPANY)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("not in a SpindleSage group");
    expect(window.location.hash).toBe("");
  });

  it("maps every error code to a message", () => {
    expect(signInErrorFromHash("#signin-error=role_conflict")).toMatch(/admin and another/);
    expect(signInErrorFromHash("#signin-error=something_new")).toMatch(/failed/);
    expect(signInErrorFromHash("#/machines/x")).toBeNull();
  });
});

describe("company session", () => {
  it("signs in from the cookie and signs out on the server", async () => {
    const client = fakeClient(() => Promise.resolve(SSO_LEAD));
    const makeClient = vi.fn(() => client);
    render(<App makeClient={makeClient} loadAuthConfig={() => Promise.resolve(COMPANY)} />);
    expect(await screen.findByText(/Carol Lead/)).toBeInTheDocument();
    expect(makeClient).toHaveBeenCalledWith(null);
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(client.signOut).toHaveBeenCalledOnce();
    expect(await screen.findByRole("link", { name: "Sign in with Contoso" })).toBeInTheDocument();
  });

  it("does not ask who is signed in without a session, so no failed sign-in is logged", async () => {
    const client = fakeClient(() => Promise.resolve(SSO_LEAD));
    (client.hasSession as ReturnType<typeof vi.fn>).mockResolvedValue({ signed_in: false });
    render(<App makeClient={() => client} loadAuthConfig={() => Promise.resolve(COMPANY)} />);
    await screen.findByRole("link", { name: "Sign in with Contoso" });
    expect(client.me).not.toHaveBeenCalled();
  });

  it("ignores a key session reported by the cookie check", async () => {
    const client = fakeClient(() => Promise.resolve({ ...SSO_LEAD, auth: "key" }));
    render(<App makeClient={() => client} loadAuthConfig={() => Promise.resolve(COMPANY)} />);
    await screen.findByRole("link", { name: "Sign in with Contoso" });
    expect(screen.queryByText(/Carol Lead/)).not.toBeInTheDocument();
  });
});
