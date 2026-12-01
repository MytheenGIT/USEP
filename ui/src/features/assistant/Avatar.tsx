import { FormEvent, useEffect, useRef, useState } from "react";
import { AvatarController, AvatarSnapshot } from "./AvatarController";
import { CommandEngine, COMMANDS } from "./CommandEngine";
import { suggestNextSteps } from "./suggestions";
import { getSpeechRecognitionCtor, listenOnce } from "./voiceInput";

interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

const rectOf = (el: Element | null): Rect | null => {
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return { left: r.left, top: r.top, width: r.width, height: r.height };
};

const AVATAR_SIZE = 64;
const MARGIN = 20;

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);

function avatarPosition(moveRect: Rect | null): { left: number; top: number } {
  if (!moveRect) {
    return { left: window.innerWidth - AVATAR_SIZE - MARGIN, top: window.innerHeight - AVATAR_SIZE - MARGIN };
  }
  const left = clamp(moveRect.left + moveRect.width + 16, 8, window.innerWidth - AVATAR_SIZE - 8);
  const top = clamp(moveRect.top + moveRect.height / 2 - AVATAR_SIZE / 2, 8, window.innerHeight - AVATAR_SIZE - 8);
  return { left, top };
}

function AvatarFace() {
  return (
    <svg className="assistant-face" width={AVATAR_SIZE} height={AVATAR_SIZE} viewBox="0 0 64 64" aria-hidden="true">
      <circle cx="32" cy="32" r="30" fill="var(--accent)" />
      <circle cx="22" cy="28" r="5" fill="var(--accent-contrast)" />
      <circle cx="42" cy="28" r="5" fill="var(--accent-contrast)" />
      <circle cx="22" cy="28" r="2.4" fill="var(--accent)" />
      <circle cx="42" cy="28" r="2.4" fill="var(--accent)" />
      <path d="M20 42 Q32 50 44 42" stroke="var(--accent-contrast)" strokeWidth="3.5" fill="none" strokeLinecap="round" />
    </svg>
  );
}

/**
 * The floating, always-visible assistant. Mounted once per authenticated session in App.tsx. Owns a
 * single AvatarController and CommandEngine for the session, subscribes to the controller's state,
 * and renders every visual the spec calls for: the character, its speech bubble, a pointer arrow, a
 * pulsing highlight ring, a tap ripple, a typing caret, and a progress list of workflow steps.
 */
export function Assistant() {
  const controllerRef = useRef<AvatarController | null>(null);
  if (!controllerRef.current) controllerRef.current = new AvatarController();
  const controller = controllerRef.current;
  const engineRef = useRef<CommandEngine | null>(null);
  if (!engineRef.current) engineRef.current = new CommandEngine();
  const engine = engineRef.current;

  const [state, setState] = useState<AvatarSnapshot>(() => controller.getState());
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const [textInput, setTextInput] = useState("");
  const [rects, setRects] = useState<{ move: Rect | null; pointer: Rect | null; highlight: Rect | null; ripple: Rect | null; typing: Rect | null }>({
    move: null,
    pointer: null,
    highlight: null,
    ripple: null,
    typing: null,
  });
  const cancelListenRef = useRef<(() => void) | null>(null);
  const [hash, setHash] = useState(() => window.location.hash);

  useEffect(() => controller.subscribe(setState), [controller]);

  useEffect(() => {
    const onHashChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  // shortcut: a 60fps poll of getBoundingClientRect, not scroll/resize listeners per overlay — cheap
  // enough here, and it is what keeps every overlay glued to its target through scrolling and resizing.
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      setRects({
        move: rectOf(state.moveTargetEl),
        pointer: rectOf(state.pointerEl),
        highlight: rectOf(state.highlightEl),
        ripple: rectOf(state.rippleEl),
        typing: rectOf(state.typingEl),
      });
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [state.moveTargetEl, state.pointerEl, state.highlightEl, state.rippleEl, state.typingEl]);

  useEffect(() => () => cancelListenRef.current?.(), []);

  const pos = avatarPosition(rects.move);
  const canListen = !!getSpeechRecognitionCtor(window);
  const suggestions = suggestNextSteps(hash);

  async function run(input: string) {
    if (busy) return;
    setOpen(true);
    setBusy(true);
    try {
      await engine.handle(input, controller);
    } finally {
      setBusy(false);
    }
  }

  /** Routes the admin's own words to whichever is waiting for them: a pending question, or a fresh command. */
  function handleUtterance(text: string) {
    if (controller.getState().awaitingReply) {
      controller.provideReply(text);
      return;
    }
    void run(text);
  }

  function toggleListen() {
    if (listening) {
      cancelListenRef.current?.();
      cancelListenRef.current = null;
      setListening(false);
      controller.setListening(false);
      return;
    }
    setListening(true);
    controller.setListening(true);
    const { result, cancel } = listenOnce(window);
    cancelListenRef.current = cancel;
    result.then((text) => {
      setListening(false);
      controller.setListening(false);
      cancelListenRef.current = null;
      if (text) handleUtterance(text);
    });
  }

  /** Stops the assistant right now: kills any speech in progress, cancels listening, and silences the current workflow. */
  function stopNow() {
    cancelListenRef.current?.();
    cancelListenRef.current = null;
    setListening(false);
    controller.stop();
    setBusy(false);
    setOpen(false);
  }

  function submitText(e: FormEvent) {
    e.preventDefault();
    const text = textInput.trim();
    if (!text) return;
    setTextInput("");
    handleUtterance(text);
  }

  const avatarCenter = { x: pos.left + AVATAR_SIZE / 2, y: pos.top + AVATAR_SIZE / 2 };

  return (
    <div className="assistant-root">
      {rects.pointer && (
        <svg className="assistant-pointer-svg" aria-hidden="true">
          <defs>
            <marker id="assistant-arrowhead" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto">
              <path d="M0,0 L8,4 L0,8 Z" fill="var(--accent)" />
            </marker>
          </defs>
          <line
            x1={avatarCenter.x}
            y1={avatarCenter.y}
            x2={rects.pointer.left + rects.pointer.width / 2}
            y2={rects.pointer.top + rects.pointer.height / 2}
            stroke="var(--accent)"
            strokeWidth={3}
            strokeDasharray="2 7"
            strokeLinecap="round"
            markerEnd="url(#assistant-arrowhead)"
          />
        </svg>
      )}

      {rects.highlight && (
        <div
          className="assistant-highlight-ring"
          style={{ left: rects.highlight.left - 6, top: rects.highlight.top - 6, width: rects.highlight.width + 12, height: rects.highlight.height + 12 }}
        />
      )}

      {rects.ripple && (
        <div
          className="assistant-ripple"
          style={{ left: rects.ripple.left + rects.ripple.width / 2, top: rects.ripple.top + rects.ripple.height / 2 }}
        />
      )}

      {rects.typing && <div className="assistant-caret" style={{ left: rects.typing.left + rects.typing.width - 10, top: rects.typing.top + rects.typing.height / 2 - 9 }} />}

      <div
        className="assistant-avatar"
        style={{ left: pos.left, top: pos.top }}
        role="button"
        tabIndex={0}
        aria-expanded={open}
        aria-label="Open the USEP assistant"
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            setOpen((o) => !o);
          }
        }}
      >
        <AvatarFace />
        {state.bubble && (
          <div className="assistant-bubble" role="status">
            {state.bubble}
          </div>
        )}
      </div>

      {open && (
        <div className="assistant-panel card" role="dialog" aria-label="Assistant commands">
          <div className="assistant-panel-head">
            <strong>Assistant</strong>
            <button type="button" className="icon-btn" aria-label="Stop and close the assistant" title="Stop and close" onClick={stopNow}>
              ✕
            </button>
          </div>

          {state.steps.length > 0 && (
            <ul className="assistant-steps">
              {state.steps.map((s, i) => (
                <li key={i} className={s.done ? "assistant-step-done" : ""}>
                  <span aria-hidden="true">{s.done ? "✓" : "○"}</span> {s.label}
                </li>
              ))}
            </ul>
          )}

          <form onSubmit={submitText} className="assistant-input-row">
            <input
              value={textInput}
              onChange={(e) => setTextInput(e.target.value)}
              placeholder={state.awaitingReply ? "Type your answer…" : "Type a command, e.g. “create connector”"}
              aria-label="Command for the assistant"
              disabled={busy && !state.awaitingReply}
            />
            {canListen && (
              <button
                type="button"
                className={listening ? "btn btn-primary assistant-mic assistant-listening" : "btn assistant-mic"}
                onClick={toggleListen}
                disabled={busy && !state.awaitingReply}
                aria-pressed={listening}
                aria-label={listening ? "Stop listening" : "Start listening"}
              >
                {listening ? "Listening…" : "🎙"}
              </button>
            )}
            <button type="submit" className="btn btn-primary" disabled={(busy && !state.awaitingReply) || !textInput.trim()}>
              Go
            </button>
          </form>

          {state.awaitingReply ? (
            <p className="muted small">Answer in the box above — your own words go straight into the form, nothing is assumed.</p>
          ) : (
            <>
              {suggestions.length > 0 && (
                <div className="assistant-suggestions">
                  <p className="muted small">What might help next:</p>
                  <ul>
                    {suggestions.map((s, i) => (
                      <li key={i}>
                        {s.command ? (
                          <button type="button" className="btn assistant-suggestion-btn" disabled={busy} onClick={() => void run(s.command!)}>
                            {s.label}
                          </button>
                        ) : (
                          <span className="muted small">{s.label}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <p className="muted small assistant-all-commands-label">All commands:</p>
              <div className="assistant-commands">
                {COMMANDS.map((c) => (
                  <button key={c.id} type="button" className="btn assistant-command-btn" disabled={busy} onClick={() => void run(c.id.replace(/-/g, " "))}>
                    {c.description}
                  </button>
                ))}
              </div>
            </>
          )}
          {!canListen && <p className="muted small">Voice input is not available in this browser, so use the buttons above or type a command.</p>}
        </div>
      )}
    </div>
  );
}
