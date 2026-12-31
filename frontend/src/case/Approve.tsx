import { useEffect, useState } from "react";
import type { Case, Proposal, ShopState } from "../contract";
import type { Api } from "../data/api";
import type { Action } from "../data/useAction";
import { clock, count, percent, seconds } from "../format";
import { ShorterLine } from "../picture/ShorterLine";
import { doNothing, isOpen, lineLengths } from "./flow";

/** A new proposal cannot be approved in its first moment, by a click that was meant for something else. */
export const SETTLE_MS = 1000;

/** What would change, in the words of the offer, what to expect and what it costs. */
export function Approve({ found, proposal, state }: { found: Case; proposal: Proposal; state: ShopState }) {
  const idle = doNothing(found);
  const tried = found.experiments.find((experiment) => experiment.id === proposal.experiment_id);
  const open = isOpen(found, state.t_s);
  const lengths = open ? lineLengths(found, state) : null;
  return (
    <section className="approve" aria-label="The change">
      <div className="approve__change">
        <p>{proposal.text}</p>
        {lengths && lengths.machines > 1 && Number.isInteger(lengths.machines) && (
          <p className="small">
            {lengths.machines} machines, so {count(lengths.now)} to {count(lengths.after)} in total.
          </p>
        )}
      </div>
      {open && <ShorterLine found={found} state={state} />}
      <dl>
        <div>
          <dt>What to expect</dt>
          <dd>
            On a copy, this brought the shop back.
            {idle && tried && (
              <>
                {" "}
                {percent(tried.outcome.failed_pct)} of orders failed there, against {percent(idle.outcome.failed_pct)}{" "}
                without a change.
              </>
            )}
          </dd>
        </div>
        <div>
          <dt>The downside</dt>
          <dd>{proposal.risk}</dd>
        </div>
      </dl>
    </section>
  );
}

export function ApproveDetails({ found, proposal, now }: { found: Case; proposal: Proposal; now: number }) {
  return (
    <section>
      <h2>About this change</h2>
      <p>In the simulated shop only. No real shop is touched.</p>
      <p>On a copy, customers were served again after {seconds(proposal.predicted_recovery_s)} of shop time.</p>
      <p>
        <b>Why this one.</b> {proposal.why}
      </p>
      {isOpen(found, now) && (
        <p>
          This offer lasts {clock(proposal.expires_at_s - now)} more in shop time, because it was tested on the shop as it
          was.
        </p>
      )}
    </section>
  );
}

/** Why a decision was refused. In these two cases the server tests the fix again by itself. */
const REFUSED: Record<string, string> = {
  stale_proposal: "The shop changed, so BLACKBOX is testing the fix again.",
  proposal_expired: "This offer ran out, so BLACKBOX is testing the fix again.",
};
const refusal = ({ error }: Action) =>
  error && (error.name === "approve" || error.name === "decline") ? error : null;
const keyOf = ({ id, revision }: Proposal) => `${id} ${revision}`;

/**
 * What became of the offer that the person came to decide on: refused, tested again, replaced. It
 * stays next to the buttons for as long as the person is on this step, while the offers change.
 */
export function OfferNote({ found, offer, action }: { found: Case; offer: Proposal | null; action: Action }) {
  const [first, setFirst] = useState(offer && keyOf(offer));
  if (offer && first === null) setFirst(keyOf(offer));
  const isNew = offer !== null && first !== null && keyOf(offer) !== first;
  const status = found.proposal?.status;
  const checking = !offer && (found.status === "investigating" || status === "stale" || status === "expired");
  return (
    <p className="go__note" role="status">
      {isNew && "This is a new offer. The fix was tested again on the shop as it is now."}
      {checking && found.status !== "closed" && REFUSED[refusal(action)?.code ?? ""]}
    </p>
  );
}

interface Props {
  /** The offer that is on the screen. Its id and revision are sent with the answer. */
  proposal: Proposal;
  live: boolean;
  api: Api;
  action: Action;
  /** Called when a decision is on its way: the pressed button goes away with the answer. */
  onDecide(): void;
}

/** The parent gives it a key for each proposal and revision, so that every new offer starts afresh. */
export function Decision({ proposal, live, api, action, onDecide }: Props) {
  const [settled, setSettled] = useState(false);
  const [sent, setSent] = useState(false);
  const [asked, setAsked] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(true), SETTLE_MS);
    return () => clearTimeout(timer);
  }, []);

  const off = !live || !settled || sent || action.pending !== null;
  const decide = async (decision: "approve" | "decline") => {
    setAsked(true);
    onDecide();
    // The buttons stay off after an answer. The next state from the server says what came of it.
    if (await action.run(decision, () => api.decide(decision, proposal))) setSent(true);
  };
  // A refusal belongs to the offer it was about, not to the one that comes after it.
  const answer = refusal(action);
  return (
    <>
      <button type="button" className="btn btn--primary go__main" disabled={off} onClick={() => void decide("approve")}>
        Approve this change
      </button>
      <button type="button" className="btn go__second" disabled={off} onClick={() => void decide("decline")}>
        Not now
      </button>
      {sent && <p role="status">Your answer is in.</p>}
      {asked && answer && (
        <p className="error" role="alert">
          {REFUSED[answer.code ?? ""] ?? answer.message}
        </p>
      )}
    </>
  );
}
