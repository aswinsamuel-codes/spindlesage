import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { ApiClient, ApiError, companySignInUrl, fetchAuthConfig, type AuthConfig, type Me } from "./api";
import { LeakAlerts } from "./components/LeakAlerts";
import { PhoneAlerts } from "./components/PhoneAlerts";
import {
  SessionProvider,
  readSsoFlag,
  readStoredKey,
  signInErrorFromHash,
  storeKey,
  storeSsoFlag,
  useSession,
} from "./session";
import { ApprovalsView } from "./views/Approvals";
import { AuditView } from "./views/Audit";
import { MachineView } from "./views/MachineDetail";
import { Overview } from "./views/Overview";
import { RecommendationView } from "./views/RecommendationView";
import { WallView } from "./views/Wall";

export type Route =
  | { name: "overview" }
  | { name: "machine"; id: string }
  | { name: "recommendation"; id: string }
  | { name: "wall" }
  | { name: "approvals" }
  | { name: "audit" };

export function parseRoute(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  if (parts[0] === "machines" && parts[1]) return { name: "machine", id: parts[1] };
  if (parts[0] === "recommendations" && parts[1]) return { name: "recommendation", id: parts[1] };
  if (parts[0] === "wall") return { name: "wall" };
  if (parts[0] === "approvals") return { name: "approvals" };
  if (parts[0] === "audit") return { name: "audit" };
  return { name: "overview" };
}

function useRoute(): Route {
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const onChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return useMemo(() => parseRoute(hash), [hash]);
}

function Login({
  onSignIn,
  error,
  config,
}: {
  onSignIn: (key: string) => void;
  error: string | null;
  config: AuthConfig | null;
}) {
  const [key, setKey] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (key.trim()) onSignIn(key.trim());
  };
  const company = config?.company_sign_in ? (config.provider_name ?? "company account") : null;
  const peopleUseKeys = config?.key_signin_for_people !== false;
  return (
    <main>
      <section className="card login">
        <h1>SpindleSage</h1>
        <p className="secondary">
          Maintenance operations dashboard.{" "}
          {company ? "Sign in with your company account." : "Sign in with your API key."}
        </p>
        {company && (
          <a className="button primary" href={companySignInUrl()} onClick={() => storeSsoFlag(true)}>
            Sign in with {company}
          </a>
        )}
        {company && (
          <p className="muted small">
            Experimental: company sign-in has so far been tested only with a local stand-in provider, not yet
            with Entra ID, Okta, Google or Keycloak.
          </p>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <form onSubmit={submit}>
          {company && (
            <p className="muted small">
              {peopleUseKeys ? "Or use an API key:" : "Wall screens: sign in with their viewer key."}
            </p>
          )}
          <label htmlFor="api-key">API key</label>
          <input
            id="api-key"
            type="password"
            autoComplete="off"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder="ss_..."
          />
          <button className={company ? undefined : "primary"} type="submit" disabled={!key.trim()}>
            Sign in
          </button>
          <p className="muted small">
            Keys are created by an administrator with <code>python -m apps.api.keys</code>. The key is kept only for
            this browser tab.
          </p>
        </form>
      </section>
    </main>
  );
}

function TopBar({ route }: { route: Route }) {
  const { me, can, signOut } = useSession();
  const links: [string, string, boolean][] = [
    ["#/", "Machines", route.name === "overview" || route.name === "machine"],
    ["#/approvals", "Approvals", route.name === "approvals"],
  ];
  if (can("read")) links.push(["#/wall", "Wall screen", false]);
  if (can("read_audit")) links.push(["#/audit", "Audit trail", route.name === "audit"]);
  return (
    <header className="topbar">
      <span className="brand">SpindleSage</span>
      <nav aria-label="Main">
        {links.map(([href, label, current]) => (
          <a key={href} href={href} aria-current={current ? "page" : undefined}>
            {label}
          </a>
        ))}
      </nav>
      <div className="who">
        <span title={me.display_name ? me.user_id : undefined}>
          {me.display_name ?? me.user_id} · {me.role.replace("_", " ")}
        </span>
        <button onClick={signOut}>Sign out</button>
      </div>
    </header>
  );
}

function Shell() {
  const route = useRoute();
  const { can } = useSession();
  if (route.name === "wall" && can("read")) return <WallView />;
  return (
    <>
      <TopBar route={route} />
      <main>
        {can("read") && <LeakAlerts />}
        {can("read") && <PhoneAlerts showStatus={route.name === "overview"} />}
        {route.name === "overview" && <Overview />}
        {route.name === "machine" && <MachineView machineId={route.id} />}
        {route.name === "recommendation" && <RecommendationView recommendationId={route.id} />}
        {route.name === "approvals" && <ApprovalsView />}
        {route.name === "audit" && <AuditView />}
      </main>
    </>
  );
}

export function App({
  makeClient = (key: string | null) => new ApiClient(key),
  loadAuthConfig = fetchAuthConfig,
}: {
  makeClient?: (key: string | null) => ApiClient;
  loadAuthConfig?: () => Promise<AuthConfig>;
}) {
  const [auth, setAuth] = useState<{ client: ApiClient; me: Me } | null>(null);
  const [error, setError] = useState<string | null>(() => signInErrorFromHash(window.location.hash));
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [checking, setChecking] = useState(() => readStoredKey() !== null || readSsoFlag());

  const signedIn = useCallback((client: ApiClient, me: Me) => {
    // A revoked key or an ended session sends the person back to the sign-in page.
    client.onUnauthorized = () => {
      storeKey(null);
      storeSsoFlag(false);
      setAuth(null);
      setError("Your sign-in has ended. Please sign in again.");
    };
    setAuth({ client, me });
    setError(null);
  }, []);

  const signIn = useCallback(
    async (key: string) => {
      const client = makeClient(key);
      try {
        const me = await client.me();
        storeKey(key);
        storeSsoFlag(false);
        signedIn(client, me);
      } catch (err) {
        storeKey(null);
        setError(err instanceof ApiError && err.status === 401 ? "That API key was not accepted." : String(err));
      } finally {
        setChecking(false);
      }
    },
    [makeClient, signedIn],
  );

  const signOut = useCallback(() => {
    const ending = auth;
    storeKey(null);
    storeSsoFlag(false);
    setAuth(null);
    if (ending?.me.auth === "sso") {
      ending.client.onUnauthorized = null;
      // Ends the session on the server; the page cannot clear the HttpOnly cookie itself.
      ending.client.signOut().catch(() => undefined);
    }
  }, [auth]);

  useEffect(() => {
    if (signInErrorFromHash(window.location.hash)) {
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    }
    const stored = readStoredKey();
    if (stored) void signIn(stored);
    let cancelled = false;
    loadAuthConfig()
      .then(async (loaded) => {
        if (cancelled) return;
        setConfig(loaded);
        if (stored || !loaded.company_sign_in) return;
        // Back from the company sign-in page, or a reload: the session cookie, if any, says who.
        const client = makeClient(null);
        if (!(await client.hasSession()).signed_in) throw new Error("no session");
        const me = await client.me();
        if (!cancelled && me.auth === "sso") {
          storeSsoFlag(true);
          signedIn(client, me);
        }
      })
      .catch(() => {
        // No company sign-in, or no session yet: the sign-in page stays.
        if (!stored) storeSsoFlag(false);
      })
      .finally(() => {
        if (!cancelled && !stored) setChecking(false);
      });
    return () => {
      cancelled = true;
    };
    // Runs once on load.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <>
      <div className="banner" role="note">
        Research build. Built-in demo data is simulated and models are trained on synthetic data. Not validated on real
        machines. SpindleSage only recommends; it never controls machines.
      </div>
      {checking ? (
        <main>
          <p className="muted">Signing in…</p>
        </main>
      ) : auth ? (
        <SessionProvider client={auth.client} me={auth.me} onSignOut={signOut}>
          <Shell />
        </SessionProvider>
      ) : (
        <Login onSignIn={signIn} error={error} config={config} />
      )}
    </>
  );
}
