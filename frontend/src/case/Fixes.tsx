import type { Case, Experiment, SystemInfo } from "../contract";
import { percent } from "../format";
import { Front } from "../picture/Front";
import { doNothing, fate, fixesOf, machinesCostMore, plainName, rankFixes, result, shortName, surprise, whyBest, whyShorter } from "./flow";
import { VerdictMark } from "./Why";

/** One small shop for each copy: what came back is lit, what did not is crossed out. */
export function FixWall({ found, system }: { found: Case; system: SystemInfo }) {
  const fixes = rankFixes(found);
  const best = fixes.find(({ id }) => id === found.proposal?.experiment_id);
  const why = whyBest(found);
  const odd = surprise(found);
  const idle = doNothing(found);
  const others = [...fixes.filter((fix) => fix !== best), ...(idle ? [idle] : [])];
  // The one that surprises comes first.
  others.sort((a, b) => Number(b === odd) - Number(a === odd));
  return (
    <div className={best ? "wall" : "wall wall--no-best"}>
      {best && (
        <section className="best" aria-label="Best of those tried">
          <Front works={best.holds} />
          <div>
            <p className="small">Best of those tried{why && `: ${why}`}</p>
            <h2>{plainName(best)}</h2>
            <p>
              <b>It works.</b> {percent(best.outcome.failed_pct)} of orders failed on the copy.
            </p>
            <p>{whyShorter(found, system)}</p>
          </div>
        </section>
      )}
      <ul className="rest" aria-label="The other copies">
        {others.map((experiment) => {
          const name = experiment === idle ? "No change" : shortName(experiment);
          const became = fate(experiment);
          return (
            <li key={experiment.id} aria-label={`${experiment === idle ? name : plainName(experiment)}: ${became}`}>
              <Front works={experiment.holds} untouched={experiment === idle} />
              {/* A lit shop says by itself that it works. */}
              <span aria-hidden="true">{experiment.holds ? name : `${name}: ${became.toLowerCase()}`}</span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** What a fix takes: machines cost money every day, a setting is changed once. */
function effort({ changes }: Experiment): string {
  if (changes.length === 0) return "Nothing";
  const settings = changes.filter((change) => change.kind !== "scale_out").length;
  const parts = [
    settings === 1 ? "1 setting" : settings > 1 ? `${settings} settings` : "",
    settings < changes.length ? "more machines" : "",
  ];
  const text = parts.filter(Boolean).join(", ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function Row({ experiment, best, idle }: { experiment: Experiment; best?: boolean; idle?: boolean }) {
  const failed = experiment.outcome.failed_pct;
  return (
    <tr className={best ? "is-best" : idle ? "is-idle" : undefined}>
      <th scope="row">
        {experiment.name}
        {best && <span className="badge">Best of those tried</span>}
        {experiment.suggested_by === "ai" && <span className="small"> AI idea</span>}
      </th>
      <td className={experiment.holds ? "text--fine" : "text--failing"}>
        <VerdictMark status={experiment.holds ? "verified" : "rejected"} /> {result(experiment)}
      </td>
      <td className="failed">
        <span className="failed__bar" aria-hidden="true">
          <i style={{ width: `${Math.min(100, Math.max(0, failed))}%` }} />
        </span>
        {percent(failed)}
      </td>
      <td>{effort(experiment)}</td>
    </tr>
  );
}

/** Every try with its numbers, and why one of them is offered. */
export function FixDetails({ found }: { found: Case }) {
  const idle = doNothing(found);
  const odd = surprise(found);
  const best = found.proposal?.experiment_id;
  const period = (idle ?? fixesOf(found)[0])?.window_s;
  return (
    <section className="fixes" aria-labelledby="fixes-title">
      <h2 id="fixes-title">All the fixes</h2>
      <p>
        Each one was tried on its own copy of the broken shop
        {period ? `, all for the same ${Math.round(period)} seconds of shop time` : ""}.
      </p>
      <div className="fixes__table" tabIndex={0} role="region" aria-labelledby="fixes-title">
        <table>
          <thead>
            <tr>
              <th scope="col">What was changed</th>
              <th scope="col">What happened</th>
              <th scope="col">Orders failed</th>
              <th scope="col">What it takes</th>
            </tr>
          </thead>
          <tbody>
            {idle && <Row experiment={idle} idle />}
            {rankFixes(found).map((fix) => (
              <Row key={fix.id} experiment={fix} best={fix.id === best} />
            ))}
          </tbody>
        </table>
      </div>
      {found.proposal && (
        <p>
          <b>Why this one.</b> {found.proposal.why}
        </p>
      )}
      {machinesCostMore(found) && (
        <p>
          <b>More machines also work.</b> But they cost more than the best fix.
        </p>
      )}
      {odd && (
        <p>
          <b>The surprise.</b> “{odd.name}” does nothing. As many orders fail as without any change.
        </p>
      )}
    </section>
  );
}
