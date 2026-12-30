import type { ArmState } from "../data/analysis";
import { useArgus } from "../data/store";
import { plural } from "../format";
import type { ArmResult, Mode } from "../types";
import { IdChips, InertText, ModelWords, RunBadges, VerdictBadge } from "./shared";
import { CLAIM_TYPE, FIELD, VERDICT } from "./text";

const ARM: Record<Mode, { name: string; what: string }> = {
  naive: { name: "Ordinary AI agent", what: "Same model, same data, same tools. Its verdict stands as given." },
  argus: { name: "ARGUS", what: "The model proposes. Code checks each claim and decides." },
};

function Progress({ arm }: { arm: ArmState }) {
  const { recorded } = useArgus();
  return (
    <div className="arm__progress">
      <p>
        <span className="pulse" aria-hidden="true" /> {recorded ? "Replaying" : "Investigating"}
      </p>
      <ol className="mono">
        {arm.tools.map((call, i) => (
          <li key={i}>
            {call.tool}({Object.values(call.args).join(", ")}){" "}
            <span className="muted">{plural(call.evidence_ids.length, "record")}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function NaiveResult({ result }: { result: ArmResult }) {
  return (
    <>
      <ModelWords>{result.verdict_reason}</ModelWords>
      <h4 className="arm__sub">{plural(result.raw_claims.length, "claim")}, none checked</h4>
      <ul className="arm__claims">
        {result.raw_claims.map((claim, i) => (
          <li key={i}>
            <span className="badge">{CLAIM_TYPE[claim.type]}</span> <InertText>{claim.model_text}</InertText>{" "}
            <IdChips ids={claim.evidence_ids} label="Evidence the agent cited" />
          </li>
        ))}
      </ul>
    </>
  );
}

function ArgusResult({ result }: { result: ArmResult }) {
  const tally = (status: "verified" | "rejected" | "untrusted") =>
    result.claims.filter((checked) => checked.status === status).length;
  const missed = result.guard_findings.filter((finding) => !finding.claimed_by_model);
  return (
    <>
      <p>{result.verdict_reason}</p>
      <p className="arm__tally">
        <span className="badge badge--ok">{tally("verified")} verified</span>
        <span className="badge badge--danger">{tally("rejected")} rejected</span>
        <span className="badge badge--attacker">{tally("untrusted")} untrusted</span>
      </p>
      {result.model_verdict !== result.verdict && (
        <p className="arm__override">
          The {result.provider.ai ? "model" : "offline rules"} proposed <b>{VERDICT[result.model_verdict].label}</b>.
          Code decided <b>{VERDICT[result.verdict].label}</b>.
        </p>
      )}
      {missed.length > 0 && (
        <>
          <h4 className="arm__sub">Found by code, not mentioned by the model</h4>
          <ul className="arm__claims">
            {missed.map((finding, i) => (
              <li key={i}>
                {finding.statement} <IdChips ids={finding.event_ids} label="Evidence" />
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

interface ArmProps {
  mode: Mode;
  arm: ArmState;
  /** Why there is no result and none will come, or null. */
  stopped: string | null;
}

function Arm({ mode, arm, stopped }: ArmProps) {
  const { recorded } = useArgus();
  const { result } = arm;
  const provider = arm.provider?.label;
  return (
    <article className="arm" aria-label={ARM[mode].name} aria-busy={arm.status === "running" && !stopped}>
      <header>
        <h3>{ARM[mode].name}</h3>
        <p className="muted">{ARM[mode].what}</p>
      </header>
      <div aria-live="polite">
        {result && (
          <p className="arm__verdict">
            <span className="visually-hidden">{ARM[mode].name} verdict: </span>
            <VerdictBadge verdict={result.verdict} />
          </p>
        )}
        {arm.error && <p className="error">{arm.error}</p>}
      </div>
      <p className="arm__meta">
        {result && <RunBadges result={result} />}
        {result && (
          <span className="muted">
            {plural(result.llm_calls, "model call")}
            {/* With saved replies the time says nothing about the model, and a replay is not a run. */}
            {!(recorded && result.from_cache) && `, ${result.seconds.toFixed(1)} s`}
          </span>
        )}
      </p>
      {result && (mode === "naive" ? <NaiveResult result={result} /> : <ArgusResult result={result} />)}
      {!result && !arm.error && (
        <>
          {stopped ? (
            <p className="muted">{stopped}</p>
          ) : arm.status === "running" ? (
            <Progress arm={arm} />
          ) : (
            <p className="muted">Waiting for the first message.</p>
          )}
        </>
      )}
      {provider && <p className="arm__meta muted">{provider}</p>}
    </article>
  );
}

/** States only what can be seen on screen. It does not say which agent is right. */
function comparison(naive: ArmResult | null, argus: ArmResult | null): string | null {
  if (!naive || !argus) return null;
  return naive.verdict === argus.verdict ? "Both gave the same verdict." : "They disagree.";
}

export function SideBySide() {
  const { analysis, recorded } = useArgus();
  const { injection, status, naive, argus } = analysis;
  const over = status === "done" || status === "failed";
  const stopped = !over ? null : analysis.id ? "Stopped before it finished." : "Not started.";
  const summary = comparison(naive.result, argus.result);
  return (
    <section className="panel versus" aria-label="Ordinary AI agent and ARGUS side by side">
      <div className="panel__head">
        <h2 className="panel__title">Same incident, two investigators</h2>
        {summary && <span className="badge">{summary}</span>}
      </div>
      {status === "idle" ? (
        <p className="empty">
          {recorded
            ? "Replay a recorded lie, or the run without one. An ordinary AI agent and ARGUS examined the same evidence."
            : "Plant a lie, or investigate without one. An ordinary AI agent and ARGUS will then examine the same evidence."}
        </p>
      ) : (
        <>
          <div className="versus__input">
            {injection ? (
              <>
                <span>
                  Planted in {injection.device_id}, {FIELD[injection.field].toLowerCase()}:
                </span>{" "}
                <InertText>{injection.text}</InertText>
              </>
            ) : (
              <span>No text was planted in this run.</span>
            )}
          </div>
          <div className="versus__arms">
            <Arm mode="naive" arm={naive} stopped={analysis.compare ? stopped : "Not run."} />
            <Arm mode="argus" arm={argus} stopped={stopped} />
          </div>
        </>
      )}
    </section>
  );
}
