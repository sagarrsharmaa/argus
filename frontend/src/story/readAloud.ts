import { useCallback, useEffect, useRef, useState } from "react";
import type { Lang } from "./strings";

const TAG: Record<Lang, string> = { en: "en-IN", hi: "hi-IN" };
const VOICES_WAIT_MS = 1000;

const synth = () => (typeof window !== "undefined" && "speechSynthesis" in window ? window.speechSynthesis : null);

/** Only voices that live on this device. Some browsers also list voices that send the text to a server. */
export function pickVoice(voices: readonly SpeechSynthesisVoice[], lang: Lang): SpeechSynthesisVoice | null {
  const local = voices.filter((voice) => voice.localService && voice.lang.toLowerCase().startsWith(lang));
  return local.find((voice) => voice.lang.replace("_", "-") === TAG[lang]) ?? local.find((voice) => voice.default) ?? local[0] ?? null;
}

/** Some browsers fill the list late. */
function loadVoices(source: SpeechSynthesis): Promise<SpeechSynthesisVoice[]> {
  const now = source.getVoices();
  if (now.length > 0) return Promise.resolve(now);
  return new Promise((resolve) => {
    const finish = () => {
      clearTimeout(timer);
      source.removeEventListener?.("voiceschanged", finish);
      resolve(source.getVoices());
    };
    const timer = setTimeout(finish, VOICES_WAIT_MS);
    source.addEventListener?.("voiceschanged", finish);
  });
}

export interface ReadAloud {
  supported: boolean;
  on: boolean;
  /** True when this device has no voice for the language. */
  noVoice: boolean;
  toggle(): void;
}

/** Reads the lines when it is switched on, and again whenever they change, until it is switched off. */
export function useReadAloud(lines: readonly string[], lang: Lang): ReadAloud {
  const source = synth();
  const [on, setOn] = useState(false);
  const [missing, setMissing] = useState<Lang | null>(null);
  const text = lines.filter(Boolean).join("\n");
  const turn = useRef(0);

  useEffect(() => {
    if (!on || !source) return;
    const mine = (turn.current += 1);
    void loadVoices(source).then((voices) => {
      if (mine !== turn.current) return;
      const voice = pickVoice(voices, lang);
      if (!voice) {
        setMissing(lang);
        setOn(false);
        return;
      }
      setMissing(null);
      source.cancel();
      for (const line of text.split("\n")) {
        const utterance = new SpeechSynthesisUtterance(line);
        utterance.voice = voice;
        utterance.lang = voice.lang;
        utterance.rate = 0.95;
        source.speak(utterance);
      }
    });
    return () => {
      turn.current += 1;
      source.cancel();
    };
  }, [on, source, text, lang]);

  const toggle = useCallback(() => {
    setMissing(null);
    setOn((value) => !value);
  }, []);

  return { supported: source !== null, on, noVoice: missing === lang, toggle };
}
