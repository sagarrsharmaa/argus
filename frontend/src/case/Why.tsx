import type { Case, Check, Hypothesis, ShopState, SystemInfo } from "../contract";
import { seconds } from "../format";
import { ShopPicture } from "../picture/ShopPicture";
import { CauseGraph } from "./CauseGraph";
import { calmCopy, isExplained, isNotNeeded, loopEnds, machinesCostMore, proofOf, ruledOut, startedIt, whoFound } from "./flow";

type Verdict = Check["status"] | "not_needed";
const verdictOf = (check: Check): Verdict => (isNotNeeded(check) ? "not_needed" : check.status);

const VERDICTS: Record<Verdict, string> = {
  verified: "Proved",
  rejected: "Ruled out",
  not_needed: "Not needed",
  unverified: "Not settled",
};
const SOURCES: Record<Hypothesis["proposed_by"], string> = {
  ai: "Suggested by AI",
  rules: "Suggested by fixed rules",
  log: "From a log line",
};
const ROLES: { role: Hypothesis["role"]; title: string }[] = [
  { role: "trigger", title: "What started it" },
  { role: "sustaining", title: "What keeps it stuck" },
];
const MARKS: Record<Verdict, React.ReactNode> = {
  verified: <path d="M2 8.5 6.5 13 14.5 3.5" />,
  rejected: <path d="M3 3l10 10M13 3 3 13" />,
  not_needed: <path d="M2 8h12" />,
  unverified: <path d="M2 8h3M7 8h3M12 8h3" />,
};

export function VerdictMark({ status }: { status: Verdict }) {
  return (
    <svg className={`verdict verdict--${status}`} width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      {MARKS[status]}
    </svg>
  );
}

/** The answer as a picture, what started it, and why it can be believed. */
export function Why({ found, state, system }: { found: Case; state: ShopState; system: SystemInfo }) {
  const causes = startedIt(found, system);
  const over = state.active_faults.length === 0;
  return (
    <section className="why" aria-label="The answer">
      <ShopPicture state={state} system={system} loop={loopEnds(found, system)} />
      {causes.length > 0 && <Chips title={over ? "Started it, now over:" : "Started it:"} names={causes} />}
      <p className="proof">
        {isExplained(found) && (
          <>
            <VerdictMark status="verified" /> <span>{proofOf(found, system)}</span>
          </>
        )}
        {/* Before there is a result, the server does not know yet whether a model took part. */}
        <span className="small">{whoFound(found)}</span>
      </p>
    </section>
  );
}

export function Chips({ title, names }: { title: string; names: string[] }) {
  return (
    <div className="chips">
      <p>{title}</p>
      <ul>
        {names.map((name) => (
          <li key={name}>{name}</li>
        ))}
      </ul>
    </div>
  );
}

const ORDER: Verdict[] = ["verified", "rejected", "not_needed", "unverified"];

/** Every possible cause of one role. The same thing can have started it and still not keep it stuck. */
function Causes({ found, role, title }: { found: Case; role: Hypothesis["role"]; title: string }) {
  const tested = found.hypotheses
    .filter((hypothesis) => hypothesis.role === role)
    .map((hypothesis) => ({
      hypothesis,
      check: found.checks.find((check) => check.hypothesis_id === hypothesis.id),
    }));
  if (tested.length === 0) return null;
  const place = (check: Check | undefined) => (check ? ORDER.indexOf(verdictOf(check)) : ORDER.length);
  const fromLog = (hypothesis: Hypothesis) => (hypothesis.proposed_by === "log" ? 0 : 1);
  tested.sort((a, b) => place(a.check) - place(b.check) || fromLog(a.hypothesis) - fromLog(b.hypothesis));
  return (
    <>
      <h3 id={`causes-${role}`}>{title}</h3>
      <ul className="causes" aria-labelledby={`causes-${role}`}>
        {tested.map(({ hypothesis, check }) => {
          const claim = hypothesis.proposed_by === "log" || check?.reason === "log_only";
          const verdict = check && verdictOf(check);
          return (
            <li key={hypothesis.id} className={`cause cause--${verdict ?? "waiting"}`}>
              <p className="cause__text">
                {verdict ? <VerdictMark status={verdict} /> : null} <span>{hypothesis.text}</span>{" "}
                {claim && <b className="cause__claim">A claim, not proof</b>}
              </p>
              <p>
                <b className="cause__verdict">{verdict ? VERDICTS[verdict] : "Being tested"}.</b> {check?.statement}{" "}
                {/* Without AI, the label at the top already says that the rest came from fixed rules. */}
                {(found.ai.ai || hypothesis.proposed_by !== "rules") && (
                  <span className="cause__source">{SOURCES[hypothesis.proposed_by]}.</span>
                )}
              </p>
            </li>
          );
        })}
      </ul>
    </>
  );
}

/** Everything behind the answer: each possible cause with its test, the chain, the steps and the limits. */
export function WhyDetails({ found, focused }: { found: Case; focused: readonly string[] }) {
  const calm = calmCopy(found);
  return (
    <section className="why-details" aria-labelledby="why-title">
      <h2 id="why-title">How it was found</h2>
      {found.summary && <p>{found.summary}</p>}
      {found.replay && !found.replay.fits && <p>{found.replay.text}</p>}
      {calm?.outcome.recovery_s ? (
        <p>Without the repeats, the copy came back after {seconds(calm.outcome.recovery_s)} of shop time.</p>
      ) : null}
      {found.hypotheses.length > 0 && (
        <p>
          Possible causes: {found.tested} tested, {ruledOut(found)} ruled out.
          {found.ai.ai && found.ai.label ? ` Fixed rules and ${found.ai.label} named suspects. Every verdict came from a test.` : ""}
        </p>
      )}
      {found.nodes.length > 0 && <CauseGraph found={found} focused={focused} />}
      <div className="why-details__parts">
        <div>
          {ROLES.map((item) => (
            <Causes key={item.role} found={found} {...item} />
          ))}
          {machinesCostMore(found) && (
            <p className="small">More machines also bring the shop back, but they cost more than the best fix.</p>
          )}
        </div>
        <div>
          <h3>What it did</h3>
          <Steps found={found} />
          {found.limits.length > 0 && <h3>What it cannot know</h3>}
          {found.limits.map((limit) => (
            <p key={limit}>{limit}</p>
          ))}
        </div>
      </div>
    </section>
  );
}

export function Steps({ found }: { found: Case }) {
  return (
    <ol className="steps" aria-label="What it did">
      {found.steps.map((step) => (
        <li key={step.id}>{step.text}</li>
      ))}
    </ol>
  );
}
