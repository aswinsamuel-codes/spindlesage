import { useState } from "react";
import { ApiError, type PhoneAlertError, type PhoneAlertStatus } from "../api";
import { fmtClock, plural } from "../format";
import { usePolling, useSession } from "../session";

const REASONS: Record<PhoneAlertError, string> = {
  token_refused: "Telegram refused the bot token. An administrator must check it on the server.",
  chat_refused: "Telegram refused the chat. Check the chat ID, and that the bot is still in the chat.",
  rate_limited: "Telegram is limiting how fast messages may be sent. The server will try again.",
  unreachable: "The server cannot reach Telegram. Check its internet connection.",
  server_error: "Telegram has a fault. The server will try again.",
  unexpected_reply: "Telegram gave an answer the server does not understand.",
  internal_error: "The sender on the SpindleSage server has stopped working. Check the server log.",
};

export function usePhoneAlerts() {
  const { client } = useSession();
  return usePolling<PhoneAlertStatus>(() => client.phoneAlerts(), "phone-alerts");
}

export function PhoneAlertFailure({ status }: { status: PhoneAlertStatus }) {
  if (!status.failing) return null;
  return (
    <div className="card alert" role="alert">
      <strong>! Phone alerts are failing.</strong>{" "}
      {(status.last_error && REASONS[status.last_error]) || "A message could not be sent in time."} Do not wait for a
      phone message; watch the screen.
    </div>
  );
}

function statusText(s: PhoneAlertStatus): string {
  if (!s.enabled) return "Phone alerts are off on this server.";
  const parts = [
    s.last_sent_utc ? `last message accepted by Telegram ${fmtClock(s.last_sent_utc)}` : "no message sent yet",
    s.queued > 0 && `${plural(s.queued, "message")} waiting`,
    s.held > 0 && `${s.held} held back by the hourly limit`,
    s.failed > 0 && `${s.failed} failed in the last day`,
  ];
  return `Phone alerts ${s.failing ? "are failing" : "are on"}: ${parts.filter(Boolean).join(" · ")}.`;
}

/** The failure warning shows on every page; the rest only where `showStatus` is set. */
export function PhoneAlerts({ showStatus }: { showStatus: boolean }) {
  const { client, can } = useSession();
  const { data, error, reload } = usePhoneAlerts();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  const sendTest = async () => {
    setBusy(true);
    setResult(null);
    try {
      await client.testPhoneAlert();
      setResult({ ok: true, text: "Test message accepted for sending. Check the phone to see whether it arrives." });
      reload();
    } catch (err) {
      const limited = err instanceof ApiError && err.status === 429;
      const text = err instanceof Error ? err.message : String(err);
      setResult({ ok: false, text: `Not sent. ${text}.${limited ? " Try again later." : ""}` });
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {data && <PhoneAlertFailure status={data} />}
      {showStatus && (data || error) && (
        <div className="row small secondary">
          <span>{error ? `Phone alert status is unknown: ${error}` : data && statusText(data)}</span>
          {!error && data?.enabled && can("manage_alerts") && (
            <button onClick={sendTest} disabled={busy}>
              Send test message
            </button>
          )}
          <span role="status" className={result && !result.ok ? "error" : undefined}>
            {result?.text}
          </span>
        </div>
      )}
    </>
  );
}
