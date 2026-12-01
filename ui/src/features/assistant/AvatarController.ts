import { navigate as routerNavigate } from "../../app/router";
import { ensureVoicesLoaded, pickVoice } from "./voiceOutput";

export const DEFAULT_TIMEOUT_MS = 4000;
export const POLL_INTERVAL_MS = 50;
export const TRANSITION_MS = 450;
export const POINT_REVEAL_MS = 250;
export const TAP_MS = 220;
export const DEFAULT_HIGHLIGHT_MS = 1200;

export interface AvatarStep {
  label: string;
  done: boolean;
}

export interface AvatarSnapshot {
  moveTargetEl: Element | null;
  bubble: string | null;
  pointerEl: Element | null;
  highlightEl: Element | null;
  rippleEl: Element | null;
  typingEl: Element | null;
  listening: boolean;
  steps: AvatarStep[];
  /** True while a workflow has asked the admin something and is waiting for their own words back. */
  awaitingReply: boolean;
}

/** Thrown when a workflow step cannot complete; the controller has already spoken why. */
export class AssistantActionError extends Error {}

/** Thrown when the admin dismissed the assistant mid-workflow — stops everything silently, with no further speech. */
export class AssistantCancelledError extends AssistantActionError {}

export interface AvatarControllerOptions {
  doc?: Document;
  win?: Window & typeof globalThis;
  /** Overrides the hash-router navigation call, for tests. */
  navigate?: (route: string) => void;
}

const emptySnapshot = (): AvatarSnapshot => ({
  moveTargetEl: null,
  bubble: null,
  pointerEl: null,
  highlightEl: null,
  rippleEl: null,
  typingEl: null,
  listening: false,
  steps: [],
  awaitingReply: false,
});

const escapeAttrValue = (value: string) => value.replace(/\\/g, "\\\\").replace(/"/g, '\\"');

/**
 * Drives the on-page avatar: finds real elements by their `data-assistant-id`, moves the avatar
 * beside them, points at them, highlights them, clicks them, types into them, navigates the hash
 * router, and speaks. Every method resolves or rejects within a bounded time, so a missing element
 * (a page the admin has not reached yet, or a stale id) never hangs a workflow — it speaks a plain
 * explanation through `speak` and throws `AssistantActionError`, which stops the workflow.
 *
 * Holds no React: it mutates real DOM nodes and keeps a small snapshot that a view subscribes to.
 */
export class AvatarController {
  private readonly doc: Document;
  private readonly win: Window & typeof globalThis;
  private readonly doNavigate: (route: string) => void;
  private state: AvatarSnapshot = emptySnapshot();
  private listeners = new Set<(state: AvatarSnapshot) => void>();
  private pendingReply: { resolve: (text: string) => void } | null = null;
  private cancelled = false;

  constructor(opts: AvatarControllerOptions = {}) {
    this.doc = opts.doc ?? document;
    this.win = opts.win ?? (window as Window & typeof globalThis);
    this.doNavigate = opts.navigate ?? routerNavigate;
  }

  subscribe(listener: (state: AvatarSnapshot) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  getState(): AvatarSnapshot {
    return this.state;
  }

  private setState(patch: Partial<AvatarSnapshot>) {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((l) => l(this.state));
  }

  private now(): number {
    return Date.now();
  }

  /** Throws immediately and silently once the admin has dismissed the assistant — no further speech, no explanation. */
  private checkCancelled(): void {
    if (this.cancelled) throw new AssistantCancelledError("stopped");
  }

  /** Lets a fresh command run normally again after a previous one was stopped. */
  clearCancelled(): void {
    this.cancelled = false;
  }

  /**
   * Stops the assistant right now: silences any speech in progress, answers a pending question with
   * nothing (so an `askUser` awaiting a reply doesn't hang), clears every overlay, and makes every
   * in-flight `wait` reject so the current workflow unwinds without doing anything further.
   */
  stop(): void {
    this.cancelled = true;
    this.win.speechSynthesis?.cancel();
    if (this.pendingReply) this.pendingReply.resolve("");
    this.setState({ bubble: null, moveTargetEl: null, pointerEl: null, highlightEl: null, rippleEl: null, typingEl: null, steps: [], awaitingReply: false, listening: false });
  }

  wait(ms: number): Promise<void> {
    this.checkCancelled();
    return new Promise((resolve, reject) => {
      this.win.setTimeout(() => {
        if (this.cancelled) reject(new AssistantCancelledError("stopped"));
        else resolve();
      }, ms);
    });
  }

  /** Polls until `predicate` is true, or rejects (after speaking why) once `timeoutMs` has passed. */
  async waitUntil(predicate: () => boolean, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<void> {
    this.checkCancelled();
    const start = this.now();
    while (!predicate()) {
      if (this.now() - start >= timeoutMs) {
        const message = "That is taking longer than expected, so I'll stop here.";
        await this.speak(message);
        throw new AssistantActionError(message);
      }
      await this.wait(POLL_INTERVAL_MS);
    }
  }

  /** Finds the element with this `data-assistant-id`, polling until it exists or the timeout passes. */
  async findElement(id: string, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<Element> {
    this.checkCancelled();
    const start = this.now();
    const selector = `[data-assistant-id="${escapeAttrValue(id)}"]`;
    for (;;) {
      const el = this.doc.querySelector(selector);
      if (el) return el;
      if (this.now() - start >= timeoutMs) {
        const message = `I can't find that on this page right now, so I'll stop here.`;
        await this.speak(message);
        throw new AssistantActionError(message);
      }
      await this.wait(POLL_INTERVAL_MS);
    }
  }

  private async resolveTarget(target: string | Element, timeoutMs?: number): Promise<Element> {
    return typeof target === "string" ? this.findElement(target, timeoutMs) : target;
  }

  /** Glides the avatar beside the target element, then waits for the move to finish. */
  async moveToElement(target: string | Element, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<void> {
    this.checkCancelled();
    const el = await this.resolveTarget(target, timeoutMs);
    this.setState({ moveTargetEl: el });
    await this.wait(TRANSITION_MS);
  }

  /** Shows a pointer arrow from the avatar to the target element. */
  async pointTo(target: string | Element, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<void> {
    this.checkCancelled();
    const el = await this.resolveTarget(target, timeoutMs);
    this.setState({ pointerEl: el });
    await this.wait(POINT_REVEAL_MS);
  }

  /** Pulses a focus ring on the target element for `durationMs`. */
  async highlightElement(target: string | Element, durationMs: number = DEFAULT_HIGHLIGHT_MS, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<void> {
    this.checkCancelled();
    const el = await this.resolveTarget(target, timeoutMs);
    this.setState({ highlightEl: el });
    await this.wait(durationMs);
    if (this.state.highlightEl === el) this.setState({ highlightEl: null });
  }

  /** Shows a tap indicator, then dispatches a real click on the target element. */
  async clickElement(target: string | Element, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<void> {
    this.checkCancelled();
    const el = await this.resolveTarget(target, timeoutMs);
    this.setState({ rippleEl: el });
    await this.wait(TAP_MS);
    (el as HTMLElement).click();
    await this.wait(TAP_MS / 2);
    if (this.state.rippleEl === el) this.setState({ rippleEl: null });
  }

  private setNativeValue(el: HTMLInputElement, value: string) {
    const proto = this.win.HTMLInputElement?.prototype;
    const setter = proto && Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, value);
    else (el as unknown as { value: string }).value = value;
  }

  /** Types `value` one character at a time into the real input, so React sees every keystroke. */
  async fillInput(target: string | Element, value: string, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<void> {
    this.checkCancelled();
    const el = (await this.resolveTarget(target, timeoutMs)) as HTMLInputElement;
    this.setState({ typingEl: el });
    this.setNativeValue(el, "");
    el.dispatchEvent(new this.win.Event("input", { bubbles: true }));
    const perChar = Math.max(10, Math.min(60, Math.floor(timeoutMs / Math.max(1, value.length + 1))));
    let typed = "";
    for (const ch of value) {
      typed += ch;
      this.setNativeValue(el, typed);
      el.dispatchEvent(new this.win.Event("input", { bubbles: true }));
      await this.wait(perChar);
    }
    el.dispatchEvent(new this.win.Event("change", { bubbles: true }));
    if (this.state.typingEl === el) this.setState({ typingEl: null });
  }

  /** Navigates the hash router to `route`, waits for the hash to actually change, then (optionally) for `waitForId` to exist. */
  async navigate(route: string, waitForId?: string, timeoutMs: number = DEFAULT_TIMEOUT_MS): Promise<void> {
    this.checkCancelled();
    const start = this.now();
    if (this.win.location.hash !== route) {
      const changed = new Promise<void>((resolve) => {
        const onChange = () => {
          this.win.removeEventListener("hashchange", onChange);
          resolve();
        };
        this.win.addEventListener("hashchange", onChange);
      });
      this.doNavigate(route);
      await Promise.race([changed, this.wait(timeoutMs)]);
      if (this.win.location.hash !== route) {
        const message = "I couldn't open that page, so I'll stop here.";
        await this.speak(message);
        throw new AssistantActionError(message);
      }
    }
    if (waitForId) {
      const remaining = Math.max(200, timeoutMs - (this.now() - start));
      await this.findElement(waitForId, remaining);
    }
  }

  /** Shows the speech bubble and reads it aloud with speechSynthesis, using the best local voice available. */
  async speak(text: string, timeoutMs: number = 6000): Promise<void> {
    this.checkCancelled();
    this.setState({ bubble: text });
    const synth = this.win.speechSynthesis;
    const Utterance = this.win.SpeechSynthesisUtterance;
    if (synth && Utterance) {
      await ensureVoicesLoaded(synth, this.win);
      await new Promise<void>((resolve) => {
        let settled = false;
        const finish = () => {
          if (settled) return;
          settled = true;
          resolve();
        };
        try {
          const utterance = new Utterance(text);
          const voice = pickVoice(synth);
          if (voice) utterance.voice = voice;
          utterance.rate = 0.98;
          utterance.pitch = 1.03;
          utterance.volume = 1;
          utterance.onend = finish;
          utterance.onerror = finish;
          synth.speak(utterance);
        } catch {
          finish();
        }
        this.win.setTimeout(finish, timeoutMs);
      });
      return;
    }
    const readMs = Math.max(600, Math.min(3500, text.length * 35));
    await this.wait(readMs);
  }

  /**
   * Speaks `question` and waits for the admin's own next words (typed or spoken) back through
   * `provideReply`. A workflow uses this whenever it needs something only the admin can supply —
   * a name, say — instead of inventing a value itself. Resolves with "" if nobody answers in time.
   */
  async askUser(question: string, timeoutMs: number = 20000): Promise<string> {
    this.checkCancelled();
    if (this.pendingReply) this.pendingReply.resolve(""); // an unanswered question never lingers once replaced
    // Registered before speaking, so an answer given while the question is still being read out is kept.
    const answer = new Promise<string>((resolve) => {
      const entry: { resolve: (text: string) => void } = {
        resolve: (text: string) => {
          if (this.pendingReply !== entry) return;
          this.pendingReply = null;
          this.win.clearTimeout(timer);
          this.setState({ awaitingReply: false });
          resolve(text);
        },
      };
      const timer = this.win.setTimeout(() => entry.resolve(""), timeoutMs);
      this.pendingReply = entry;
      this.setState({ awaitingReply: true });
    });
    await this.speak(question);
    return answer;
  }

  /** Answers a pending `askUser` question with the admin's own words. Returns false if nothing was asked. */
  provideReply(text: string): boolean {
    if (!this.pendingReply) return false;
    this.pendingReply.resolve(text);
    return true;
  }

  setListening(listening: boolean): void {
    this.setState({ listening });
  }

  beginSteps(labels: string[]): void {
    this.setState({ steps: labels.map((label) => ({ label, done: false })) });
  }

  completeStep(index: number): void {
    const steps = this.state.steps.map((s, i) => (i === index ? { ...s, done: true } : s));
    this.setState({ steps });
  }

  clearSteps(): void {
    this.setState({ steps: [] });
  }

  reset(): void {
    this.state = emptySnapshot();
    this.listeners.forEach((l) => l(this.state));
  }
}
