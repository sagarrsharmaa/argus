import { useEffect, useRef, useState } from "react";
import type { Health, ShopState, SystemInfo } from "../contract";
import type { Api } from "../data/api";
import type { Action } from "../data/useAction";
import { ChooseFaults, FAULT_SECONDS } from "./ChooseFaults";

/** Single problems that are enough to keep the shop down after they are over. Most are not. */
const READY = [
  { label: "Payments crashes", kind: "crash", target: "payments" },
  { label: "The database gets slow", kind: "latency", target: "postgres" },
];

/** Only ordinary words from the server, never the name of a setting. */
const PLAIN_SENTENCE = /^[A-Z][a-z]*( [a-z]+)+\.$/;

interface Props {
  api: Api;
  action: Action;
  system: SystemInfo | null;
  health: Health | null;
  state: ShopState | null;
  live: boolean;
}

/** What is not needed to follow the story, behind one small button. */
export function Controls({ api, action, system, health, state, live }: Props) {
  const [open, setOpen] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const off = !live || action.pending !== null;
  const running = state?.running ?? true;
  // The server refuses a second break while the first one lasts.
  const broken = (state?.active_faults.length ?? 0) > 0;
  const scenario = system?.scenarios[0];
  const ready = READY.flatMap(({ label, kind, target }) => {
    const info = system?.faults.find((fault) => fault.kind === kind && fault.targets.includes(target));
    return info ? [{ label, fault: { kind, target, magnitude: info.default_magnitude, duration_s: FAULT_SECONDS } }] : [];
  });

  useEffect(() => {
    if (!open) return;
    const leave = (event: Event) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", leave);
    document.addEventListener("focusin", leave);
    return () => {
      document.removeEventListener("pointerdown", leave);
      document.removeEventListener("focusin", leave);
    };
  }, [open]);

  /** The pressed button goes away with the menu, so the keyboard goes on from the one that opened it. */
  const then = (act: () => void) => () => {
    opener.current?.focus();
    setOpen(false);
    act();
  };

  return (
    <div
      className="more"
      ref={box}
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) then(() => {})();
      }}
    >
      <button
        type="button"
        className="btn more__open"
        ref={opener}
        aria-expanded={open}
        aria-controls="more-panel"
        onClick={() => setOpen(!open)}
      >
        More
      </button>
      <div id="more-panel" className="more__panel" hidden={!open}>
        <button type="button" className="btn" disabled={off} onClick={then(() => void action.run("reset", () => api.control("reset")))}>
          Start over
        </button>
        <button
          type="button"
          className="btn"
          disabled={off}
          onClick={then(() => void action.run("pause", () => api.control(running ? "pause" : "resume")))}
        >
          {running ? "Pause" : "Continue"}
        </button>
        <p id="choices">Choose what goes wrong</p>
        <div className="more__choices" role="group" aria-labelledby="choices">
          <button
            type="button"
            className="btn"
            disabled={off || broken || !scenario}
            onClick={then(() => void action.run("break", () => api.break({ scenario: scenario!.id })))}
          >
            Three small problems at once
          </button>
          {ready.map(({ label, fault }) => (
            <button
              key={label}
              type="button"
              className="btn"
              disabled={off || broken}
              onClick={then(() => void action.run("break", () => api.break({ faults: [fault] })))}
            >
              {label}
            </button>
          ))}
          <button type="button" className="btn" disabled={off || broken || !system} onClick={then(() => setChoosing(true))}>
            Build your own
          </button>
        </div>
        {health && !health.voice.configured && (
          <p className="small">{PLAIN_SENTENCE.test(health.voice.reason) ? health.voice.reason : "Voice is not set up here."}</p>
        )}
      </div>
      {choosing && system && (
        <ChooseFaults
          system={system}
          action={action}
          off={off}
          onBreak={(faults) => action.run("choose", () => api.break({ faults }))}
          onClose={() => {
            action.clearError();
            setChoosing(false);
          }}
        />
      )}
    </div>
  );
}
