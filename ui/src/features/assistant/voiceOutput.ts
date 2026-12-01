/**
 * Picks the best-sounding voice this browser already has installed, instead of whatever default
 * `speechSynthesis` falls back to (often a flat, robotic-sounding one). Everything here stays local
 * and offline: it only chooses among voices the OS/browser ships, never fetches one.
 */
const PREFERRED_VOICE_NAMES = [
  "Google UK English Female",
  "Google US English",
  "Microsoft Aria Online (Natural) - English (United States)",
  "Microsoft Jenny Online (Natural) - English (United States)",
  "Microsoft Libby Online (Natural) - English (United Kingdom)",
  "Samantha",
  "Karen",
  "Moira",
  "Tessa",
  "Serena",
  "Daniel",
];

/** Chrome (and others) load voices asynchronously; resolves once they're ready, or after a short wait regardless. */
export function ensureVoicesLoaded(synth: SpeechSynthesis, win: Window = window, timeoutMs = 300): Promise<void> {
  if (synth.getVoices().length) return Promise.resolve();
  return new Promise((resolve) => {
    const done = () => {
      synth.removeEventListener("voiceschanged", done);
      resolve();
    };
    synth.addEventListener("voiceschanged", done);
    win.setTimeout(done, timeoutMs);
  });
}

export function pickVoice(synth: SpeechSynthesis): SpeechSynthesisVoice | undefined {
  const voices = synth.getVoices();
  if (!voices.length) return undefined;
  for (const name of PREFERRED_VOICE_NAMES) {
    const found = voices.find((v) => v.name === name);
    if (found) return found;
  }
  // A voice the OS runs locally (not a generic/legacy one named just after its language) sounds the least robotic.
  const naturalLocal = voices.find((v) => v.lang.startsWith("en") && v.localService && /natural|enhanced|premium/i.test(v.name));
  if (naturalLocal) return naturalLocal;
  const anyLocalEnglish = voices.find((v) => v.lang.startsWith("en") && v.localService);
  if (anyLocalEnglish) return anyLocalEnglish;
  return voices.find((v) => v.lang.startsWith("en")) ?? voices[0];
}
