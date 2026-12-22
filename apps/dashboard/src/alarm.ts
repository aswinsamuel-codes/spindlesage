import { useCallback, useEffect, useState } from "react";

// The emergency sound. Browsers block sound until the user has clicked on the page, and
// report that only through the state of the audio context.

const REPEAT_MS = 10_000;
let audio: AudioContext | null = null;

async function soundAllowed(): Promise<boolean> {
  try {
    audio ??= new AudioContext();
    // While sound is blocked, resume() stays pending until the next click.
    if (audio.state !== "running") await Promise.race([audio.resume(), new Promise((r) => setTimeout(r, 300))]);
    return audio.state === "running";
  } catch {
    return false;
  }
}

/** Three short beeps. False when the browser does not allow sound. */
async function beep(): Promise<boolean> {
  if (!(await soundAllowed()) || !audio) return false;
  for (const at of [0, 0.3, 0.6]) {
    const tone = audio.createOscillator();
    tone.frequency.value = 880;
    tone.connect(audio.destination);
    tone.start(audio.currentTime + at);
    tone.stop(audio.currentTime + at + 0.18);
  }
  return true;
}

/**
 * Beep now and every 10 seconds while `ringing`. `alwaysCheck` also finds out whether sound
 * is allowed while nothing rings. `test` beeps once; from a click it also turns sound on.
 */
export function useAlarm(ringing: boolean, alwaysCheck = false) {
  const [sound, setSound] = useState<"unknown" | "on" | "blocked">("unknown");
  useEffect(() => {
    if (!ringing && !alwaysCheck) return;
    let current = true;
    const run = async () => {
      const ok = await (ringing ? beep() : soundAllowed());
      if (current) setSound(ok ? "on" : "blocked");
    };
    void run();
    const timer = window.setInterval(run, REPEAT_MS);
    return () => {
      current = false;
      window.clearInterval(timer);
    };
  }, [ringing, alwaysCheck]);
  const test = useCallback(async () => setSound((await beep()) ? "on" : "blocked"), []);
  return { sound, test };
}
