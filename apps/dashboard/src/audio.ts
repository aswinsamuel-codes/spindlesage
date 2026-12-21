// Turns a microphone recording or an audio file into what the API accepts:
// 16-bit mono WAV at 16 kHz, 10 seconds at most.

export const RATE = 16000;
export const MAX_SECONDS = 10;

export function encodeWav(samples: Float32Array, rate = RATE): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(44 + samples.length * 2);
  const view = new DataView(bytes.buffer);
  const text = (at: number, s: string) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, samples.length * 2, true);
  samples.forEach((s, i) => view.setInt16(44 + i * 2, Math.round(Math.max(-1, Math.min(1, s)) * 32767), true));
  return bytes;
}

export function toBase64(bytes: Uint8Array): string {
  let text = "";
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(text);
}

/** Decode any audio the browser can play. */
export async function toWav(source: Blob): Promise<Uint8Array<ArrayBuffer>> {
  const decoder = new OfflineAudioContext(1, 1, RATE);
  let audio: AudioBuffer;
  try {
    audio = await decoder.decodeAudioData(await source.arrayBuffer());
  } catch {
    throw new Error("This browser cannot read that audio file. Try WAV or MP3.");
  }
  // The offline context mixes to mono; decoding already resampled to 16 kHz.
  const length = Math.min(audio.length, MAX_SECONDS * RATE);
  const mixer = new OfflineAudioContext(1, length, RATE);
  const node = mixer.createBufferSource();
  node.buffer = audio;
  node.connect(mixer.destination);
  node.start();
  return encodeWav((await mixer.startRendering()).getChannelData(0));
}

/** Record from the microphone until `stop` settles or 10 seconds pass. */
export async function record(stop: Promise<void>, onStart: () => void): Promise<Blob> {
  if (!navigator.mediaDevices) throw new Error("Recording needs https:// or this computer's own address.");
  // Phone-call clean-up would remove exactly the steady machine noise we want.
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
  });
  try {
    const recorder = new MediaRecorder(stream);
    const parts: Blob[] = [];
    recorder.ondataavailable = (e) => parts.push(e.data);
    const done = new Promise<void>((resolve) => (recorder.onstop = () => resolve()));
    recorder.start();
    onStart();
    await Promise.race([stop, new Promise((r) => setTimeout(r, MAX_SECONDS * 1000)), done]);
    if (recorder.state !== "inactive") recorder.stop();
    await done;
    return new Blob(parts, { type: recorder.mimeType });
  } finally {
    stream.getTracks().forEach((t) => t.stop());
  }
}
