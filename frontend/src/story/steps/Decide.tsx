import { useState } from "react";
import type { AnalysisState } from "../../data/analysis";
import { useArgus } from "../../data/store";
import { Icon, Laptop, Sign } from "../icons";
import type { Truth } from "../model";
import type { Pose } from "../Robot";
import type { Strings } from "../strings";
import type { Story } from "../useStory";
import { poseOf } from "./Check";

/** Recorded as who decided. The story asks for no name, because nobody needs one to practise. */
const OPERATOR = "Story visitor";

export function decideWords(t: Strings, analysis: AnalysisState, truth: Truth | null): { title: string; body: string; pose: Pose } {
  const { decide } = t;
  const verdict = analysis.argus.result?.verdict;
  const { containment } = analysis;
  if (!verdict) return { title: decide.none, body: decide.noneBody, pose: "point" };
  if (verdict === "cleared") return { title: decide.cleared, body: decide.clearedBody, pose: poseOf(verdict, truth) };
  if (verdict === "needs_review") return { title: decide.unsure, body: decide.unsureBody, pose: "unsure" };
  if (!containment) return { title: decide.noSuggestion, body: decide.noSuggestionBody, pose: "unsure" };
  const n = containment.isolate.length;
  if (containment.status === "approved") return { title: decide.unplugged(n), body: decide.practice, pose: "point" };
  if (containment.status === "rejected") return { title: decide.kept(n), body: decide.keptBody, pose: "point" };
  return { title: decide.attack(n), body: decide.attackBody, pose: "point" };
}

/**
 * The two choices, in the bar at the bottom while a decision is open. This is the only part of the
 * story that may call decide(), and only from a person's click.
 */
export function Choice({ t, count }: { t: Strings; count: number }) {
  const { decide } = useArgus();
  const [busy, setBusy] = useState(false);
  const act = async (action: "approve" | "reject") => {
    setBusy(true);
    await decide(action, OPERATOR);
    setBusy(false);
  };
  return (
    <div className="s-choice">
      <button type="button" className="s-quiet s-quiet--large" disabled={busy} onClick={() => void act("reject")}>
        {t.decide.keep(count)}
      </button>
      <button type="button" className="s-main" disabled={busy} onClick={() => void act("approve")}>
        <Icon name="plug" />
        {busy ? t.decide.saving : t.decide.unplug(count)}
      </button>
    </div>
  );
}

export function Decide({ story }: { story: Story }) {
  const { analysis, decisionError } = useArgus();
  const { t, group, nameOf } = story;
  const words = t.decide;
  const { containment } = analysis;
  const verdict = analysis.argus.result?.verdict;
  if (!verdict) return null;

  const isolate = containment?.isolate ?? [];
  return (
    <div className="s-decide">
      <div className="s-sockets">
        <p className={`s-verdict s-answer--${verdict}`}>
          <Sign kind={verdict} />
          <strong>{t.check.answer[verdict]}</strong>
        </p>
        <ul>
          {group.map((item) => {
            const off = containment?.status === "approved" && isolate.includes(item.id);
            return (
              <li key={item.id} className="s-socket" data-off={off}>
                <Laptop bars={off ? 0 : item.bars} />
                <b>{nameOf(item.id)}</b>
                <svg viewBox="0 0 40 90" aria-hidden="true">
                  <path className="s-socket__cable" d="M20 0v40" />
                  <path className="s-socket__plug" d="M10 40h20v9a10 10 0 0 1-20 0ZM15 58v9M25 58v9" />
                  <path className="s-socket__wall" d="M6 70h28v18H6ZM15 76v6M25 76v6" />
                </svg>
                <span>{off ? words.off : containment && !isolate.includes(item.id) ? words.staysOn : words.on}</span>
              </li>
            );
          })}
        </ul>
      </div>
      {/* After unplugging, the title says this already. */}
      {containment && containment.status !== "approved" && <p className="s-practice">{words.practice}</p>}
      {decisionError && (
        <p className="s-error" role="alert">
          {words.failed} <span lang="en">{decisionError}</span>
        </p>
      )}
    </div>
  );
}
