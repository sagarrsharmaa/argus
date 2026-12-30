import { useArgus } from "../../data/store";
import { Icon, Laptop } from "../icons";
import { heldOut, type EndingKind, type Truth } from "../model";
import type { Pose } from "../Robot";
import type { Strings } from "../strings";

/** Both need a known truth. Only these two went well for everyone in the story. Every other ending stays calm. */
const HAPPY: ReadonlySet<EndingKind> = new Set(["unplugged", "falseAlarm"]);
export const isHappy = (kind: EndingKind) => HAPPY.has(kind);

export function endWords(t: Strings, kind: EndingKind, truth: Truth | null, real: boolean) {
  const known = truth && kind !== "none" && kind !== "undecided";
  const pose: Pose = isHappy(kind) ? "happy" : kind === "none" || kind === "undecided" || kind.startsWith("left") || kind.endsWith("Unknown") ? "point" : "unsure";
  return {
    title: t.end.title[kind],
    body: t.end.body[kind],
    truth: known ? t.end.truth[real ? "real" : "madeUp"][truth] : "",
    pose,
  };
}

/** One small computer for each real one, so the result can be counted instead of read. */
function Count({ label, found, of, words }: { label: string; found: number; of: number; words: string }) {
  return (
    <div className="s-count">
      <span>{label}</span>
      <div className="s-count__row" aria-hidden="true">
        {Array.from({ length: of }, (_, i) => (
          <span key={i} data-found={i < found}>
            <Laptop />
            {i < found && <Icon name="tick" />}
          </span>
        ))}
      </div>
      <b>{words}</b>
    </div>
  );
}

export function End({ t, onFull }: { t: Strings; onFull(): void }) {
  const { evaluation, evaluationError } = useArgus();
  const { end } = t;
  const days = heldOut(evaluation);
  return (
    <section className="s-card s-result">
      <h2>{end.result}</h2>
      {days.length > 0 ? (
        <>
          <p>{end.resultBody(days.length)}</p>
          {days.map(({ bots, argus, other }, i) => (
            <div key={i} className="s-day">
              <h3>{end.day(i + 1)}</h3>
              <Count label={end.argusFound} found={argus} of={bots} words={end.found(argus, bots)} />
              <Count label={end.otherFound} found={other} of={bots} words={end.found(other, bots)} />
            </div>
          ))}
          <p className="s-quiet-text">{end.limits(days.map((day) => day.unlabelled))}</p>
        </>
      ) : (
        <p>{evaluationError ?? end.notMeasured}</p>
      )}
      <button type="button" className="s-quiet" onClick={onFull}>
        {end.full}
      </button>
    </section>
  );
}
