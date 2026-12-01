import { SpeechRecognitionLike } from "./speechRecognition";

/** The constructor for whichever vendor-prefixed speech recognition API this browser has, if any. */
export function getSpeechRecognitionCtor(win: Window = window): (new () => SpeechRecognitionLike) | null {
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

/**
 * Starts one listening turn. Resolves with the recognized phrase, or `null` if nothing was heard
 * or recognition failed. Calling `cancel()` stops listening without waiting for a result.
 */
export function listenOnce(win: Window = window): { result: Promise<string | null>; cancel: () => void } {
  const Ctor = getSpeechRecognitionCtor(win);
  if (!Ctor) return { result: Promise.resolve(null), cancel: () => undefined };
  const recognition = new Ctor();
  recognition.lang = "en-US";
  recognition.continuous = false;
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;
  const result = new Promise<string | null>((resolve) => {
    let settled = false;
    const finish = (value: string | null) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    recognition.onresult = (ev) => finish(ev.results[0]?.[0]?.transcript ?? null);
    recognition.onerror = () => finish(null);
    recognition.onend = () => finish(null);
    try {
      recognition.start();
    } catch {
      finish(null);
    }
  });
  return { result, cancel: () => recognition.abort() };
}
