import { useEffect, useRef, useState } from "react";
import type { FaultInfo, FaultRequest, SystemInfo } from "../contract";
import type { Action } from "../data/useAction";
import { strength, targetLabel } from "../format";

export const MOST_FAULTS = 3;
export const FAULT_SECONDS = 60;

interface Props {
  system: SystemInfo;
  action: Action;
  off: boolean;
  /** Resolves to whether the server took it. */
  onBreak(faults: FaultRequest[]): Promise<boolean>;
  onClose(): void;
}

export function ChooseFaults({ system, action, off, onBreak, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  /** The chosen target of each chosen fault. */
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const picked = system.faults.filter((fault) => chosen[fault.kind] !== undefined);
  const full = picked.length >= MOST_FAULTS;

  useEffect(() => dialog.current?.showModal(), []);

  const toggle = (fault: FaultInfo) =>
    setChosen(({ [fault.kind]: target, ...others }) =>
      target === undefined ? { ...others, [fault.kind]: fault.targets[0] ?? "" } : others,
    );
  const send = async () => {
    const worked = await onBreak(
      picked.map((fault) => ({
        kind: fault.kind,
        target: chosen[fault.kind]!,
        magnitude: fault.default_magnitude,
        duration_s: FAULT_SECONDS,
      })),
    );
    if (worked) dialog.current?.close();
  };

  return (
    <dialog ref={dialog} className="choose" aria-labelledby="choose-title" onClose={onClose}>
      <h2 id="choose-title">Build your own</h2>
      <p>
        Pick up to {MOST_FAULTS} problems. They start together, and after {FAULT_SECONDS} seconds of shop time they are
        taken away again. Small problems alone often do nothing.
      </p>
      <ul>
        {system.faults.map((fault) => {
          const target = chosen[fault.kind];
          const on = target !== undefined;
          const amount = strength(fault.default_magnitude, fault.unit);
          return (
            <li key={fault.kind} className={on ? "is-on" : undefined}>
              <label>
                <input type="checkbox" checked={on} disabled={!on && full} onChange={() => toggle(fault)} />
                <span>
                  <b>{fault.label}</b>
                  {amount && <span className="choose__amount"> {amount}</span>}
                  <span className="choose__plain">{fault.plain}</span>
                </span>
              </label>
              {on && fault.targets.length > 1 && (
                <select
                  aria-label={`Where: ${fault.label}`}
                  value={target}
                  onChange={(event) => setChosen({ ...chosen, [fault.kind]: event.target.value })}
                >
                  {fault.targets.map((name) => (
                    <option key={name} value={name}>
                      {targetLabel(system, name)}
                    </option>
                  ))}
                </select>
              )}
            </li>
          );
        })}
      </ul>
      {action.error && (
        <p className="error" role="alert">
          {action.error.message}
        </p>
      )}
      <div className="choose__end">
        <p role="status">{full ? `That is the most: ${MOST_FAULTS}.` : `${picked.length} chosen`}</p>
        <button type="button" className="btn" onClick={() => dialog.current?.close()}>
          Cancel
        </button>
        <button
          type="button"
          className="btn btn--primary"
          disabled={off || picked.length === 0}
          onClick={() => void send()}
        >
          Break it
        </button>
      </div>
    </dialog>
  );
}
