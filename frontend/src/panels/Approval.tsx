import { useId, useState } from "react";
import { useArgus } from "../data/store";
import type { Containment } from "../types";
import { IdChips } from "./shared";
import { VERDICT } from "./text";

function Decide({ proposal }: { proposal: Containment }) {
  const { decide, decisionError } = useArgus();
  const [operator, setOperator] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const nameId = useId();
  const name = operator.trim();
  const ready = name !== "" && confirmed && !busy;

  const act = async (action: "approve" | "reject") => {
    if (!ready) return;
    setBusy(true);
    await decide(action, name);
    setBusy(false);
  };

  return (
    <div className="approval__form">
      <div className="approval__name">
        <label htmlFor={nameId}>Your name</label>
        <input
          id={nameId}
          className="input"
          value={operator}
          maxLength={60}
          autoComplete="off"
          onChange={(event) => setOperator(event.target.value)}
        />
      </div>
      <label className="approval__confirm">
        <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
        I reviewed the evidence for {proposal.isolate.length === 1 ? "this device" : "these devices"}
      </label>
      <div className="actions">
        <button type="button" className="btn btn--danger" disabled={!ready} onClick={() => void act("approve")}>
          {busy ? "Saving…" : "Approve simulated isolation"}
        </button>
        <button type="button" className="btn" disabled={!ready} onClick={() => void act("reject")}>
          Reject
        </button>
      </div>
      {!ready && !busy && <p className="muted">Enter a name and tick the box to decide.</p>}
      {decisionError && (
        <p className="error" role="alert">
          {decisionError}
        </p>
      )}
    </div>
  );
}

function Proposal({ proposal }: { proposal: Containment }) {
  const kept = Object.entries(proposal.not_isolated);
  return (
    <>
      <p>
        {proposal.status === "approved" ? "Isolated in simulation: " : "Suggested smallest set to isolate: "}
        <IdChips ids={proposal.isolate} label="Devices to isolate" />
      </p>
      <p>{proposal.effect}</p>
      {kept.length > 0 && (
        <ul className="approval__kept">
          {kept.map(([device, why]) => (
            <li key={device}>
              Not isolated: <IdChips ids={[device]} label="Device left connected" /> <span className="muted">{why}</span>
            </li>
          ))}
        </ul>
      )}
      <div aria-live="polite">
        {proposal.status !== "pending" && (
          <p className={`approval__done approval__done--${proposal.status}`}>
            <b>{proposal.status === "approved" ? "Approved" : "Rejected"}</b> by {proposal.decided_by ?? "unknown"}
            {proposal.decided_at && ` at ${new Date(proposal.decided_at).toLocaleTimeString()}`}. No real network was
            changed.
          </p>
        )}
      </div>
      {proposal.status === "pending" && <Decide key={proposal.proposal_id} proposal={proposal} />}
    </>
  );
}

function emptyMessage({ analysis }: ReturnType<typeof useArgus>): string {
  const { result } = analysis.argus;
  if (result) return `Nothing to approve. The verdict is "${VERDICT[result.verdict].label}", so no isolation is proposed.`;
  if (analysis.status === "running") return "Waiting for the ARGUS verdict.";
  if (analysis.status === "failed") return "Nothing to approve. The investigation did not finish.";
  return "A proposal appears here only after ARGUS confirms a coordinated attack.";
}

/** The only panel that may call decide(), and only from a person's click. */
export function Approval() {
  const argus = useArgus();
  const { containment } = argus.analysis;
  return (
    <section className="panel approval" aria-label="Containment approval">
      <div className="panel__head">
        <h2 className="panel__title">Containment</h2>
        <span className="badge badge--review">SIMULATED</span>
        <span className="muted">A person must decide</span>
      </div>
      {containment ? <Proposal proposal={containment} /> : <p className="empty">{emptyMessage(argus)}</p>}
    </section>
  );
}
