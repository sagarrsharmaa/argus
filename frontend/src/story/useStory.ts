import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useArgus } from "../data/store";
import type { Injection } from "../types";
import { computersOf, truthOf, type Computer, type Truth } from "./model";
import { STRINGS, type Lang, type StepId, type Strings } from "./strings";

export const STEPS: readonly StepId[] = ["start", "look", "compare", "trick", "check", "decide", "end"];
const LANG_KEY = "argus.lang";

function savedLang(): Lang {
  try {
    return localStorage.getItem(LANG_KEY) === "hi" ? "hi" : "en";
  } catch {
    return "en"; // Storage can be blocked. Then the choice lasts only for this page.
  }
}

export interface Story {
  lang: Lang;
  setLang(lang: Lang): void;
  t: Strings;
  step: StepId;
  /** The furthest step reached, as a position in STEPS. */
  reached: number;
  go(step: StepId): void;
  choosePlace(id: string): void;
  computers: Computer[];
  group: Computer[];
  nameOf(id: string): string;
  guesses: ReadonlySet<string>;
  toggleGuess(id: string): void;
  truth: Truth | null;
  /** Starts a check and moves to it. */
  send(injection: Injection | null): void;
}

/** Where the visitor is. It lives above both views, so the expert view does not lose the place. */
export function useStory(): Story {
  const { incident, evaluation, loadEvaluation, selectIncident, runAnalysis } = useArgus();
  const [lang, setLangState] = useState<Lang>(savedLang);
  const [step, setStep] = useState<StepId>("start");
  const [reached, setReached] = useState(0);
  const [guessed, setGuessed] = useState<Record<string, readonly string[]>>({});
  const t = STRINGS[lang];
  const incidentId = incident?.id ?? "";

  useEffect(() => void loadEvaluation(), [loadEvaluation]);

  const setLang = useCallback((next: Lang) => {
    setLangState(next);
    try {
      localStorage.setItem(LANG_KEY, next);
    } catch {
      // See savedLang.
    }
  }, []);

  const go = useCallback((next: StepId) => {
    setStep(next);
    setReached((old) => Math.max(old, STEPS.indexOf(next)));
  }, []);

  // The store can also change the place, for example when it shows a run that is still going.
  const place = useRef("");
  useEffect(() => {
    if (!incidentId || incidentId === place.current) return;
    if (place.current) setReached((old) => Math.min(old, STEPS.indexOf("compare")));
    place.current = incidentId;
  }, [incidentId]);

  const choosePlace = useCallback(
    (id: string) => {
      if (id !== incidentId) selectIncident(id);
      setStep("look");
      setReached(1);
    },
    [incidentId, selectIncident],
  );

  const computers = useMemo(() => (incident ? computersOf(incident) : []), [incident]);
  const names = useMemo(() => new Map(computers.map((item) => [item.id, item.number])), [computers]);
  const nameOf = useCallback((id: string) => t.computer(names.get(id) ?? "?"), [names, t]);

  const guesses = useMemo(() => new Set(guessed[incidentId]), [guessed, incidentId]);
  const toggleGuess = useCallback(
    (id: string) =>
      setGuessed((old) => {
        const now = old[incidentId] ?? [];
        return { ...old, [incidentId]: now.includes(id) ? now.filter((item) => item !== id) : [...now, id] };
      }),
    [incidentId],
  );

  const send = useCallback(
    (injection: Injection | null) => {
      void runAnalysis(injection, true);
      setStep("check");
      setReached(STEPS.indexOf("check"));
    },
    [runAnalysis],
  );

  return {
    lang,
    setLang,
    t,
    step,
    reached,
    go,
    choosePlace,
    computers,
    group: useMemo(() => computers.filter((item) => item.inGroup), [computers]),
    nameOf,
    guesses,
    toggleGuess,
    truth: truthOf(evaluation, incidentId),
    send,
  };
}
