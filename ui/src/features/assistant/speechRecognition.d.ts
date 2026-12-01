/**
 * The speech *recognition* half of the Web Speech API (unlike SpeechSynthesis, this half is not
 * in TypeScript's DOM lib) is only ever reached through `getSpeechRecognition()` in VoiceInput.ts,
 * which already does the `in window` check these types describe — so this file only needs to
 * describe the shape once that check has passed.
 */
export interface SpeechRecognitionResultLike {
  [index: number]: { transcript: string };
}

export interface SpeechRecognitionEventLike extends Event {
  results: ArrayLike<SpeechRecognitionResultLike>;
}

export interface SpeechRecognitionLike extends EventTarget {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: ((ev: Event) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

declare global {
  interface Window {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  }
}
