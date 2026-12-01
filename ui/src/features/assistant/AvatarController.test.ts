import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { vi } from "vitest";
import { AssistantActionError, AssistantCancelledError, AvatarController } from "./AvatarController";

// There is no real `window`/`document` in the Node test environment (and no jsdom dependency in
// this project), so every test builds the small subset of each that AvatarController actually uses.
function makeEnv(querySelector: (selector: string) => Element | null = () => null) {
  const doc = { querySelector } as unknown as Document;
  const win = {
    location: { hash: "" },
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    setTimeout,
    clearTimeout,
  } as unknown as Window & typeof globalThis;
  return { doc, win };
}

describe("AvatarController — missing elements and timeouts", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("resolves as soon as the element exists", async () => {
    const el = {} as Element;
    const { doc, win } = makeEnv(() => el);
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    await expect(controller.findElement("new-connector")).resolves.toBe(el);
  });

  it("rejects findElement once the timeout passes, having spoken a clear reason", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    const promise = controller.findElement("nav-settings", 1000);
    const assertion = expect(promise).rejects.toThrow(AssistantActionError);
    await vi.advanceTimersByTimeAsync(6000);
    await assertion;
    expect(controller.getState().bubble).toMatch(/can't find/i);
  });

  it("moveToElement, pointTo, highlightElement and clickElement all stop on a missing target", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    for (const call of [
      () => controller.moveToElement("nav-settings", 300),
      () => controller.pointTo("nav-settings", 300),
      () => controller.highlightElement("nav-settings", 1200, 300),
      () => controller.clickElement("nav-settings", 300),
    ]) {
      const assertion = expect(call()).rejects.toThrow(AssistantActionError);
      await vi.advanceTimersByTimeAsync(6000);
      await assertion;
    }
  });

  it("navigate stops once the hash never changes", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined }); // a no-op navigate never changes the hash
    const promise = controller.navigate("#/settings", undefined, 500);
    const assertion = expect(promise).rejects.toThrow(AssistantActionError);
    await vi.advanceTimersByTimeAsync(6000);
    await assertion;
  });

  it("navigate resolves once the hash actually changes", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({
      doc,
      win,
      navigate: (route) => {
        win.location.hash = route;
      },
    });
    // Simulate the real hashchange event firing from our own navigate stub above.
    const originalAdd = win.addEventListener;
    let fire: (() => void) | undefined;
    win.addEventListener = ((type: string, cb: () => void) => {
      if (type === "hashchange") fire = cb;
      originalAdd(type, cb);
    }) as typeof win.addEventListener;
    const navigatePromise = controller.navigate("#/settings", undefined, 2000);
    await vi.advanceTimersByTimeAsync(10);
    fire?.();
    await expect(navigatePromise).resolves.toBeUndefined();
  });
});

describe("AvatarController — asking the admin instead of inventing an answer", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("resolves with the admin's own reply, and clears awaitingReply", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    const askPromise = controller.askUser("What should I call it?");
    await vi.advanceTimersByTimeAsync(1000); // lets the question's own speak() finish first
    expect(controller.getState().awaitingReply).toBe(true);
    expect(controller.provideReply("Payments Platform")).toBe(true);
    await expect(askPromise).resolves.toBe("Payments Platform");
    expect(controller.getState().awaitingReply).toBe(false);
  });

  it("resolves with an empty string if nobody answers in time", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    const askPromise = controller.askUser("What should I call it?", 1000);
    await vi.advanceTimersByTimeAsync(6000);
    await expect(askPromise).resolves.toBe("");
  });

  it("keeps an answer given while the question is still being read out", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    const askPromise = controller.askUser("What should I call it?");
    expect(controller.provideReply("Payments")).toBe(true);
    await vi.advanceTimersByTimeAsync(5000); // the question finishes being read out
    await expect(askPromise).resolves.toBe("Payments");
  });

  it("provideReply is a no-op when nothing was asked", () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    expect(controller.provideReply("hello")).toBe(false);
  });
});

describe("AvatarController — stopping on demand", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("cuts a workflow short and silences speech, with no further explanation spoken", async () => {
    const el = {} as Element;
    const { doc, win } = makeEnv(() => el);
    const cancel = vi.fn();
    const synthWin = { ...win, speechSynthesis: { cancel } } as unknown as Window & typeof globalThis;
    const controller = new AvatarController({ doc, win: synthWin, navigate: () => undefined });

    const workflow = (async () => {
      await controller.moveToElement("a");
      await controller.wait(1000); // stop() fires while this is in flight
      await controller.speak("should never run"); // must throw before setting the bubble
    })();
    const assertion = expect(workflow).rejects.toThrow(AssistantCancelledError);

    await vi.advanceTimersByTimeAsync(10);
    controller.stop();
    await vi.advanceTimersByTimeAsync(1100); // lets the in-flight wait(1000) actually fire and reject
    await assertion;
    expect(cancel).toHaveBeenCalled();
    expect(controller.getState().bubble).toBeNull();
  });

  it("resolves askUser immediately on stop, instead of leaving it hanging", async () => {
    const { doc, win } = makeEnv();
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    const askPromise = controller.askUser("Which one?", 20000);
    await vi.advanceTimersByTimeAsync(1000);
    controller.stop();
    await expect(askPromise).resolves.toBe("");
  });

  it("clearCancelled lets a fresh command run normally again", async () => {
    const el = {} as Element;
    const { doc, win } = makeEnv(() => el);
    const controller = new AvatarController({ doc, win, navigate: () => undefined });
    controller.stop();
    controller.clearCancelled();
    await expect(controller.findElement("a")).resolves.toBe(el);
  });
});
