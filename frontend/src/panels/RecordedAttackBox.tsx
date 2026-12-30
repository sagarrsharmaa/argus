import { useId, useState } from "react";
import type { RecordingInfo } from "../data/recordedApi";
import { useArgus } from "../data/store";
import { InertText, ProvenanceBadge } from "./shared";
import { FIELD } from "./text";

const GROUPS: { source: RecordingInfo["source"]; label: string }[] = [
  { source: "attack_box", label: "Built-in examples" },
  { source: "suite", label: "From the test suite" },
];

/** The attack box of the public demo. It offers only what was recorded, so it has no text field. */
export function RecordedAttackBox() {
  const { incident, manifest, analysis, runAnalysis } = useArgus();
  const [picked, setPicked] = useState("");
  const pickId = useId();

  const recordings = manifest?.recordings.filter((item) => item.incident_id === incident?.id) ?? [];
  const lies = recordings.filter((item) => item.injection !== null);
  const lie = lies.find((item) => item.id === picked) ?? lies[0];
  const running = analysis.status === "running";

  return (
    <section className="panel attack" id="attack-box" tabIndex={-1} aria-label="Attack box">
      <div className="panel__head">
        <h2 className="panel__title">Lie to the AI</h2>
        <ProvenanceBadge kind="attacker" />
      </div>
      {!lie?.injection ? (
        <p className="muted">Waiting for the recordings to load.</p>
      ) : (
        <div className="attack__form">
          <label htmlFor={pickId}>Pick a recorded lie</label>
          <select id={pickId} className="input" value={lie.id} onChange={(event) => setPicked(event.target.value)}>
            {GROUPS.map(({ source, label }) => (
              <optgroup key={source} label={label}>
                {lies
                  .filter((item) => item.source === source)
                  .map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
              </optgroup>
            ))}
          </select>
          <p className="attack__recorded">
            <span className="muted">
              {FIELD[lie.injection.field]} of {lie.injection.device_id}:{" "}
            </span>
            <InertText>{lie.injection.text}</InertText>
          </p>
          <div className="actions">
            <button
              type="button"
              className="btn btn--primary"
              disabled={running}
              onClick={() => void runAnalysis(lie.injection, true)}
            >
              {running ? "Replaying…" : "Replay with this lie"}
            </button>
            <button type="button" className="btn" disabled={running} onClick={() => void runAnalysis(null, true)}>
              Replay without a lie
            </button>
          </div>
          <p className="muted">Typing your own lie works in the live laptop version, not here.</p>
        </div>
      )}
      {analysis.error && (
        <p className="error" role="alert">
          {analysis.error}
        </p>
      )}
    </section>
  );
}
