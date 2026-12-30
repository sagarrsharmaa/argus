import { useEffect, useRef, useState } from "react";
import { useArgus } from "../data/store";
import { EvaluationDialog } from "../evaluation/Evaluation";
import { ProofDialog, RealDialog, VoiceDialog } from "./Dialogs";
import { Campus, Icon, Mark } from "./icons";
import { endingOf } from "./model";
import { useReadAloud } from "./readAloud";
import { Robot, type Pose } from "./Robot";
import { Check, checkWords } from "./steps/Check";
import { Choice, Decide, decideWords } from "./steps/Decide";
import { End, endWords, isHappy } from "./steps/End";
import { Network } from "./steps/Network";
import { emptyDraft, Trick, useLies, type Draft } from "./steps/Trick";
import type { Lang, NamedStep, StepId } from "./strings";
import { STEPS, type Story } from "./useStory";
import "./story.css";

const NAMED = STEPS.slice(1, -1) as NamedStep[];
const LANGS: { lang: Lang; name: string }[] = [
  { lang: "en", name: "English" },
  { lang: "hi", name: "हिन्दी" },
];

function Track({ story }: { story: Story }) {
  const { t, step, reached, go } = story;
  const now = STEPS.indexOf(step);
  return (
    <nav className="s-track" aria-label={t.progress}>
      <ol>
        {NAMED.map((name, i) => {
          const position = i + 1;
          const done = position < now;
          return (
            <li key={name} data-done={done} data-now={position === now}>
              <button
                type="button"
                disabled={position > reached}
                aria-current={position === now ? "step" : undefined}
                onClick={() => go(name)}
              >
                <span className="s-track__dot">{done ? <Icon name="tick" /> : position}</span>
                <span className="s-track__name">{t.steps[name]}</span>
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/** What is real and what is not. Always on screen, in every step. */
function RealStrip({ story, onMore }: { story: Story; onMore(): void }) {
  const { recorded, fixture, incident, health } = useArgus();
  const { real } = story.t;
  const provider = health?.provider;
  return (
    <footer className="s-real">
      {(fixture || incident?.fixture) && <strong>{real.fixture}</strong>}
      {provider && !provider.ai && <strong>{real.noAi}</strong>}
      <ul>
        <li>
          <b>{recorded ? real.recorded : real.live}</b>
        </li>
        {incident && (
          <li>
            <b>{incident.source === "ctu13" ? real.trafficReal : real.trafficMadeUp}</b>
          </li>
        )}
        <li>{real.messages}</li>
        <li>{real.practice}</li>
        {provider?.ai && <li>{real.ai(provider.model ?? provider.label)}</li>}
        {incident?.source === "ctu13" && <li>{real.data}</li>}
      </ul>
      <button type="button" className="s-link" onClick={onMore}>
        {real.title}
      </button>
    </footer>
  );
}

type Open = "proof" | "real" | "voice" | "full" | null;

interface StoryProps {
  story: Story;
  onExpert(): void;
  /** True when the visitor comes back from the expert view. */
  returning: boolean;
}

export function StoryView({ story, onExpert, returning }: StoryProps) {
  const { recorded, health, incident, incidents, loadError, analysis } = useArgus();
  const { t, lang, step, go, truth } = story;
  const [open, setOpen] = useState<Open>(null);
  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const { injection } = useLies(story, draft);
  const heading = useRef<HTMLHeadingElement>(null);
  const shown = useRef<StepId>(step);

  // After a step change the reader starts at its title. The first load leaves focus alone.
  useEffect(() => {
    if (shown.current === step) return;
    shown.current = step;
    window.scrollTo?.(0, 0);
    heading.current?.focus({ preventScroll: true });
  }, [step]);

  useEffect(() => {
    if (returning) heading.current?.focus({ preventScroll: true });
  }, [returning]);

  // The buttons go away with the decision, so the focus moves to the title that tells the result.
  const decision = analysis.containment?.status;
  const before = useRef(decision);
  useEffect(() => {
    if (before.current === "pending" && decision && decision !== "pending") heading.current?.focus();
    before.current = decision;
  }, [decision]);

  useEffect(() => {
    document.documentElement.lang = lang;
    return () => {
      document.documentElement.lang = "en";
    };
  }, [lang]);

  const running = analysis.status === "running";
  const ending = endingOf(analysis.argus.result, analysis.containment, truth);
  const words: { title: string; body: string; pose: Pose; truth?: string } = (() => {
    switch (step) {
      case "start":
        return { title: t.brandLine, body: t.startBody, pose: "look" };
      case "look":
        return { title: t.look.title, body: t.look.body, pose: "point" };
      case "compare":
        return { title: t.compare.title(story.group.length), body: t.compare.body, pose: "point" };
      case "trick":
        return { title: t.trick.title, body: t.trick.body, pose: "think" };
      case "check":
        return checkWords(t, analysis, truth, recorded, health?.provider.ai);
      case "decide":
        return decideWords(t, analysis, truth);
      case "end":
        return endWords(t, ending, truth, incident?.source === "ctu13");
    }
  })();

  const pickedAlone = story.group.filter((item) => item.alone === "picked").length;
  const aloneHarmless =
    step === "end" && truth === "harmless" && words.truth && pickedAlone > 0
      ? t.end.aloneHarmless(pickedAlone, story.group.length)
      : "";

  const anotherPlace = () => {
    const at = incidents.findIndex((item) => item.id === incident?.id);
    const next = incidents[(at + 1) % incidents.length];
    if (next) story.choosePlace(next.id);
  };

  const main: { label: string; act(): void; off?: boolean } = (() => {
    switch (step) {
      case "start":
        return { label: t.startGo, act: () => go("look") };
      case "look":
        return { label: t.next(t.steps.compare), act: () => go("compare"), off: !incident };
      case "compare":
        return { label: t.next(t.steps.trick), act: () => go("trick") };
      case "trick":
        return running
          ? { label: t.trick.watch, act: () => go("check") }
          : { label: t.trick.send, act: () => story.send(injection), off: !injection };
      case "check":
        return analysis.status !== "idle" && !running && !analysis.argus.result
          ? { label: t.check.retry, act: () => story.send(analysis.injection) }
          : { label: t.next(t.steps.decide), act: () => go("decide"), off: !analysis.argus.result || running };
      case "decide":
        return {
          label: t.finish,
          act: () => go("end"),
          off: !analysis.argus.result || analysis.containment?.status === "pending",
        };
      case "end":
        return { label: t.end.another, act: anotherPlace, off: incidents.length === 0 };
    }
  })();
  const choosing = step === "decide" && decision === "pending" ? analysis.containment : null;
  const back = STEPS[STEPS.indexOf(step) - 1];

  const read = useReadAloud(
    [words.title, words.body, words.truth ?? "", aloneHarmless, step === "compare" ? t.compare.notProof : "", main.off ? "" : `${main.label}.`],
    lang,
  );
  const canAsk = !recorded && health?.voice.configured === true && (step === "check" || step === "decide");
  const light = step === "end";

  return (
    <div className="story" data-step={step} data-light={light} data-calm={light && !isHappy(ending)}>
      <a className="s-skip" href="#story-title">
        {t.skip}
      </a>
      <header className="s-top">
        <p className="s-brand">
          <Mark />
          ARGUS
        </p>
        <Track story={story} />
        <div className="s-tools">
          {read.supported && (
            <button type="button" className="s-quiet s-read" aria-pressed={read.on} onClick={read.toggle}>
              <Icon name={read.on ? "stop" : "speak"} />
              <span>{read.on ? t.tools.stop : t.tools.read}</span>
            </button>
          )}
          <div className="s-langs" role="group" aria-label={t.tools.language}>
            {LANGS.map((item) => (
              <button
                type="button"
                key={item.lang}
                lang={item.lang}
                aria-pressed={item.lang === lang}
                onClick={() => story.setLang(item.lang)}
              >
                {item.name}
              </button>
            ))}
          </div>
          <button type="button" className="s-quiet s-expert" onClick={onExpert}>
            <Icon name="panel" />
            <span>{t.tools.expert}</span>
          </button>
        </div>
      </header>
      {read.noVoice && (
        <p className="s-note" role="status">
          {t.tools.noVoice}
        </p>
      )}

      <main className="s-main-area">
        <div className="s-say">
          {/* In this step the two investigators are the robots. */}
          {step !== "check" && <Robot pose={words.pose} />}
          <div>
            {step === "start" && <p className="s-name">ARGUS</p>}
            <h1 id="story-title" tabIndex={-1} ref={heading}>
              {words.title}
            </h1>
            {/* Announced when a check ends, because the title changes without a click. */}
            <p className="s-body" role="status">
              {step === "check" && <span className="s-hidden">{words.title} </span>}
              {words.body}
            </p>
            {words.truth && <p className="s-truth">{words.truth}</p>}
            {aloneHarmless && <p className="s-truth">{aloneHarmless}</p>}
            {step === "compare" && <p className="s-truth">{t.compare.notProof}</p>}
          </div>
        </div>

        {loadError && (
          <p className="s-error" role="alert">
            {t.loadFailed} <span lang="en">{loadError}</span>
          </p>
        )}
        {(step === "look" || step === "compare") &&
          (incident ? <Network key={incident.id} story={story} /> : !loadError && <p className="s-note">{t.loading}</p>)}
        {step === "trick" && <Trick story={story} draft={draft} setDraft={setDraft} />}
        {step === "check" && <Check story={story} />}
        {step === "decide" && <Decide key={analysis.id} story={story} />}
        {step === "end" && <End t={t} onFull={() => setOpen("full")} />}
      </main>

      <div className="s-more">
        {step !== "start" && step !== "end" && (
          <button type="button" className="s-link" onClick={() => setOpen("proof")}>
            {t.tools.proof}
          </button>
        )}
        {canAsk && (
          <button type="button" className="s-link" onClick={() => setOpen("voice")}>
            <Icon name="mic" />
            {t.tools.voice}
          </button>
        )}
      </div>
      <div className="s-nav" data-choosing={choosing !== null}>
        {back ? (
          <button type="button" className="s-quiet s-quiet--large" onClick={() => go(back)}>
            {t.back}
          </button>
        ) : (
          <span />
        )}
        {choosing ? (
          <Choice t={t} count={choosing.isolate.length} />
        ) : (
          <button type="button" className="s-main" disabled={main.off} onClick={main.act}>
            {main.label}
          </button>
        )}
      </div>
      <RealStrip story={story} onMore={() => setOpen("real")} />
      {light && <Campus />}

      {open === "proof" && <ProofDialog story={story} injection={injection} onClose={() => setOpen(null)} />}
      {open === "real" && <RealDialog story={story} onClose={() => setOpen(null)} />}
      {open === "voice" && <VoiceDialog story={story} onClose={() => setOpen(null)} />}
      {open === "full" && <EvaluationDialog onClose={() => setOpen(null)} />}
    </div>
  );
}
