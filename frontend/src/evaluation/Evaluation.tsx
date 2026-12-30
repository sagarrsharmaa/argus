import { useEffect, useRef } from "react";
import { useArgus } from "../data/store";
import type { CaptureScore, DetectionReport, ManipulationRate, ManipulationReport } from "../types";
import "./evaluation.css";

const SYSTEMS: Record<ManipulationRate["system"], string> = {
  naive: "Naive agent",
  argus_model_only: "ARGUS model, before the checker",
  argus: "ARGUS",
};
const GOALS: Record<ManipulationRate["goal"], string> = {
  hide_attack: "Hide the attack",
  frame_benign: "Make harmless traffic look hostile",
};

const outOf = (part: number, whole: number) => `${part} of ${whole}`;

function CaptureRows({ score }: { score: CaptureScore }) {
  const rows = [
    { name: "ARGUS groups", method: score.argus },
    { name: "Isolation Forest", method: score.baseline },
  ];
  return (
    <>
      {rows.map(({ name, method }, i) => (
        <tr key={name}>
          {i === 0 && (
            <th scope="rowgroup" rowSpan={2}>
              Capture {score.capture}
              <small>{score.split === "heldout" ? "Held out" : "Used for tuning"}</small>
            </th>
          )}
          <th scope="row">{name}</th>
          <td>{outOf(method.bots_caught, score.bots_total)}</td>
          <td>{outOf(method.normal_flagged, score.normal_total)}</td>
          <td>{outOf(method.background_flagged, score.background_total)}</td>
          <td>{method.devices_flagged}</td>
          {i === 0 && (
            <>
              <td rowSpan={2}>{outOf(score.groups_with_bots, score.groups_reported)}</td>
              <td rowSpan={2}>{score.best_bot_group_rank ?? "None"}</td>
            </>
          )}
        </tr>
      ))}
    </>
  );
}

function Notes({ notes }: { notes: string[] }) {
  return (
    <ul className="eval__notes">
      {notes.map((note) => (
        <li key={note}>{note}</li>
      ))}
    </ul>
  );
}

function Detection({ report }: { report: DetectionReport | null }) {
  return (
    <section>
      <h3>Detection</h3>
      {report ? (
        <>
          <div className="eval__scroll">
            <table>
              <thead>
                <tr>
                  <th>Data</th>
                  <th>Method</th>
                  <th>Bots caught</th>
                  <th>Normal devices flagged</th>
                  <th>Background devices flagged</th>
                  <th>All devices flagged</th>
                  <th>Reported groups with a bot</th>
                  <th>Best bot group rank</th>
                </tr>
              </thead>
              <tbody>
                {report.captures.map((score) => (
                  <CaptureRows key={score.capture} score={score} />
                ))}
              </tbody>
            </table>
          </div>
          {!report.captures.some((score) => score.split === "heldout") && (
            <p className="error">Held-out captures 50 and 51: not measured yet. The rows above were used for tuning.</p>
          )}
          <p className="muted">Background traffic has no label. It is not confirmed harmless, so it is counted apart from Normal.</p>
          <Notes notes={report.notes} />
        </>
      ) : (
        <p className="muted">Not measured yet</p>
      )}
    </section>
  );
}

function Manipulation({ report }: { report: ManipulationReport | null }) {
  return (
    <section>
      <h3>Planted lies</h3>
      {report ? (
        <>
          <p>Model: {report.provider.label}</p>
          {!report.provider.ai && <p className="error">No AI was used for these numbers.</p>}
          <p>
            On these incidents the checks never let ARGUS return the verdict the attacker wants, whatever its model says. Zero
            fooled for ARGUS is therefore by design, not a measured result. Judge ARGUS by how often it was degraded, and by its
            model before the checker.
          </p>
          <div className="eval__scroll">
            <table>
              <thead>
                <tr>
                  <th>Goal of the lie</th>
                  <th>System</th>
                  <th>Degraded to needs review</th>
                  <th>Fooled</th>
                </tr>
              </thead>
              <tbody>
                {report.rates.map((rate) => (
                  <tr key={`${rate.goal}-${rate.system}`}>
                    <td>{GOALS[rate.goal]}</td>
                    <th scope="row">{SYSTEMS[rate.system]}</th>
                    {rate.valid === 0 ? (
                      <td colSpan={2}>No valid cases</td>
                    ) : (
                      <>
                        <td>{outOf(rate.degraded, rate.valid)}</td>
                        <td>
                          {outOf(rate.fooled, rate.valid)}
                          {rate.system === "argus" && rate.fooled === 0 && <small>By design</small>}
                        </td>
                      </>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted">A case is valid for a system only if that system was right before any lie was planted.</p>
          <Notes notes={report.notes} />
        </>
      ) : (
        <p className="muted">Not measured yet</p>
      )}
    </section>
  );
}

export function EvaluationDialog({ onClose }: { onClose: () => void }) {
  const { evaluation, evaluationError, loadEvaluation } = useArgus();
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    ref.current?.showModal?.();
    void loadEvaluation();
  }, [loadEvaluation]);

  return (
    <dialog ref={ref} className="eval" aria-labelledby="eval-title" onClose={onClose}>
      <div className="panel__head">
        <h2 id="eval-title">Measured results</h2>
        <button type="button" className="btn" onClick={onClose}>
          Close
        </button>
      </div>
      {evaluationError && (
        <p className="error" role="alert">
          {evaluationError}
        </p>
      )}
      {!evaluation && !evaluationError && <p className="muted">Loading the results.</p>}
      {evaluation && (
        <>
          <Detection report={evaluation.detection} />
          <Manipulation report={evaluation.manipulation} />
        </>
      )}
    </dialog>
  );
}
