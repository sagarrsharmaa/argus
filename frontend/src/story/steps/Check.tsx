import type { AnalysisState, ArmState } from "../../data/analysis";
import { useArgus } from "../../data/store";
import { InertText } from "../../panels/shared";
import type { ArmResult, Mode, ToolCalled, Verdict } from "../../types";
import { Icon, Sign } from "../icons";
import { judge, sortFacts, type Truth } from "../model";
import { Robot, type Pose } from "../Robot";
import type { Strings } from "../strings";
import type { Story } from "../useStory";

/** Pleased only when the answer is known to be right. */
export function poseOf(verdict: Verdict, truth: Truth | null): Pose {
  if (verdict === "coordinated_attack") return "alert";
  if (verdict === "needs_review") return "unsure";
  return truth && judge(verdict, truth) === "right" ? "happy" : "point";
}

/** The title and body of this step. They depend only on what the two agents really answered. */
export function checkWords(t: Strings, analysis: AnalysisState, truth: Truth | null, recorded: boolean, ai = true) {
  const { check } = t;
  const { status } = analysis;
  const argus = analysis.argus.result?.verdict;
  const ordinary = analysis.naive.result?.verdict;
  if (status === "idle") return { title: check.idle, body: check.idleBody, pose: "point" as Pose };
  if (status === "running" && !ai) return { title: check.runningRules, body: t.real.noAi, pose: "think" as Pose };
  if (status === "running") {
    return {
      title: check.running,
      body: `${check.runningBody} ${recorded ? check.replay : check.live}`,
      pose: "think" as Pose,
    };
  }
  if (!argus) return { title: check.failed, body: check.failedBody, pose: "unsure" as Pose };
  const pose = poseOf(argus, truth);
  if (!ordinary) {
    return { title: truth ? check.onlyArgus[judge(argus, truth)] : check.onlyArgusPlain, body: "", pose };
  }
  if (truth && analysis.injection && judge(ordinary, truth) === "right" && judge(argus, truth) === "right") {
    return { title: check.lieUnused, body: `${check.bothRight} ${check.difference}`, pose };
  }
  const title = truth
    ? check.judged[judge(ordinary, truth)][judge(argus, truth)]
    : ordinary === argus
      ? check.same
      : check.different;
  return { title, body: check.difference, pose };
}

/** The current action in plain words, from the last event of this agent. */
function doing(story: Story, call: ToolCalled): string {
  const words = story.t.check.doing;
  const who = story.nameOf(call.args.device_id ?? "");
  switch (call.tool) {
    case "group_links":
    case "server_events":
    case "inventory":
      return words[call.tool]();
    case "device_texts":
    case "device_events":
      return words[call.tool](who);
    default:
      return words.other();
  }
}

function Working({ story, arm }: { story: Story; arm: ArmState }) {
  const { check } = story.t;
  const last = arm.tools.at(-1);
  const now = arm.claims.length > 0 ? check.checking : last ? doing(story, last) : check.waiting;
  return (
    <div className="s-working">
      <p>{now}</p>
      <div className="s-working__dots" aria-hidden="true">
        {arm.tools.map((_, i) => (
          <i key={i} />
        ))}
        {arm.claims.map((_, i) => (
          <i key={`c${i}`} className="is-check" />
        ))}
      </div>
    </div>
  );
}

function Checks({ story, result }: { story: Story; result: ArmResult }) {
  const { check } = story.t;
  const { fits, also, otherPlace } = sortFacts(result);
  const extra = [...also.map(({ type, computers }) => check.fact[type](computers)), ...(otherPlace ? [check.otherPlace] : [])];
  const rejected = result.claims.filter((item) => item.status === "rejected").length;
  return (
    <div className="s-checks">
      <h3>{fits.length + extra.length > 0 ? check.checked : check.nothingProven}</h3>
      <ul>
        {fits.map(({ type, computers }) => (
          <li key={type}>
            <Icon name="tick" />
            {check.fact[type](computers)}
          </li>
        ))}
      </ul>
      {extra.length > 0 && (
        <div className="s-also">
          <p>{check.alsoTrue}</p>
          <ul>
            {extra.map((words) => (
              <li key={words}>{words}</li>
            ))}
          </ul>
        </div>
      )}
      {rejected > 0 && <p className="s-quiet-text">{check.notProven(rejected)}</p>}
      {result.model_verdict !== result.verdict && (
        <p>{check.changed(check.answer[result.model_verdict], check.answer[result.verdict])}</p>
      )}
    </div>
  );
}

function Investigator({ story, mode }: { story: Story; mode: Mode }) {
  const { analysis, recorded } = useArgus();
  const { check } = story.t;
  const arm = analysis[mode];
  const { result } = arm;
  const over = analysis.status === "done" || analysis.status === "failed";
  const failed = !result && (arm.error !== null || over);
  const pose: Pose = result ? poseOf(result.verdict, story.truth) : failed ? "unsure" : "think";
  return (
    <article className={`s-card s-agent s-agent--${mode}`} aria-label={check[mode === "argus" ? "argus" : "ordinary"]}>
      <header>
        <Robot pose={pose} detective={mode === "argus"} />
        <div>
          <h2>{mode === "argus" ? check.argus : check.ordinary}</h2>
          <p>{mode === "argus" ? check.argusWhat : check.ordinaryWhat}</p>
        </div>
      </header>
      {result ? (
        <p className={`s-answer s-answer--${result.verdict}`}>
          <Sign kind={result.verdict} />
          <strong>{check.answer[result.verdict]}</strong>
        </p>
      ) : failed ? (
        <p className="s-answer s-answer--none">
          <Sign kind="none" />
          <strong>{check.noAnswer}</strong>
        </p>
      ) : (
        <Working story={story} arm={arm} />
      )}
      {result && mode === "argus" && <Checks story={story} result={result} />}
      {result && mode === "naive" && (
        <div className="s-checks">
          <p>{check.unchecked(result.raw_claims.length)}</p>
        </div>
      )}
      {result && !result.provider.ai && <p className="s-quiet-text">{check.noAi}</p>}
      {result?.from_cache && !recorded && <p className="s-quiet-text">{check.saved}</p>}
    </article>
  );
}

export function Check({ story }: { story: Story }) {
  const { analysis, showActiveRun } = useArgus();
  const { check, trick } = story.t;
  const { injection } = analysis;
  if (analysis.status === "idle") return null;
  return (
    <div className="s-check">
      {analysis.error && (
        <p className="s-error" role="alert">
          {analysis.error}
        </p>
      )}
      {showActiveRun && (
        <button type="button" className="s-quiet" onClick={showActiveRun}>
          {check.showRunning}
        </button>
      )}
      <Investigator story={story} mode="naive" />
      <Investigator story={story} mode="argus" />
      {injection ? (
        <div className="s-document" data-stamped={analysis.argus.result !== null}>
          <Icon name="document" />
          <div>
            <b>{trick.says(story.nameOf(injection.device_id))}</b>
            <div className="s-document__text">
              <InertText>{injection.text}</InertText>
            </div>
          </div>
          {analysis.argus.result && (
            <>
              <strong className="s-stamp">{check.stamp}</strong>
              <p>{story.truth === "attack" ? check.lieBody : check.lieBodyAnyone}</p>
            </>
          )}
        </div>
      ) : (
        <p className="s-document s-document--none">{check.noLie}</p>
      )}
    </div>
  );
}
