import { useEffect, useRef, useState } from "react";
import { startVoice, type Speaker } from "./voiceSession";

type Phase = "off" | "connecting" | "listening" | "speaking";
interface Line {
  who: Speaker;
  text: string;
}
const KEPT_LINES = 20;

const PHASES: Record<Phase, string> = {
  off: "",
  connecting: "Connecting. Allow the microphone if the browser asks.",
  listening: "Listening. Say something.",
  speaking: "BLACKBOX is speaking.",
};
const NAMES: Record<Speaker, string> = { you: "You", blackbox: "BLACKBOX" };

function Microphone() {
  return (
    <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2">
      <rect x="8" y="2" width="6" height="11" rx="3" />
      <path d="M4.5 10.5a6.5 6.5 0 0 0 13 0M11 17v3.5" strokeLinecap="round" />
    </svg>
  );
}

interface Props {
  reachable: boolean;
  /** What makes sense to say now. */
  phrase: string;
  onFocus(services: string[]): void;
}

/** Starts and ends a voice call. It stays on every step, so that a call goes on through the story. */
export function Talk({ reachable, phrase, onFocus }: Props) {
  const [phase, setPhase] = useState<Phase>("off");
  const [error, setError] = useState<string | null>(null);
  const [ended, setEnded] = useState(false);
  const [lines, setLines] = useState<Line[]>([]);
  const audio = useRef<HTMLAudioElement>(null);
  const abort = useRef<AbortController | null>(null);

  const end = () => {
    abort.current?.abort();
    abort.current = null;
    setPhase("off");
    setEnded(true);
  };
  useEffect(() => () => abort.current?.abort(), []);

  const start = async () => {
    if (!audio.current || abort.current) return;
    const controller = new AbortController();
    abort.current = controller;
    const { signal } = controller;
    /** Runs the rest only while this call is the current one. */
    const live =
      <T extends unknown[]>(handle: (...args: T) => void) =>
      (...args: T) => {
        if (!signal.aborted) handle(...args);
      };
    const fail = live((message: string) => {
      setError(message);
      end();
    });
    setError(null);
    setEnded(false);
    setLines([]);
    setPhase("connecting");
    try {
      await startVoice(
        audio.current,
        {
          onFocus: live(onFocus),
          onLine: live((who, text) => setLines((old) => [...old, { who, text }].slice(-KEPT_LINES))),
          onSpeaking: live((speaking) => setPhase(speaking ? "speaking" : "listening")),
          onEnded: live(end),
          onError: fail,
        },
        signal,
      );
      live(() => setPhase((now) => (now === "connecting" ? "listening" : now)))();
    } catch (cause) {
      fail(cause instanceof Error ? cause.message : "The voice call could not start.");
    }
  };

  const off = phase === "off";
  // The last line of each side is enough to follow the call.
  const last = lines.filter((line, i) => !lines.slice(i + 1).some(({ who }) => who === line.who));
  return (
    <>
      <button
        type="button"
        className="btn go__talk"
        aria-describedby={off ? "talk-privacy" : undefined}
        disabled={off && !reachable}
        onClick={off ? () => void start() : end}
      >
        <Microphone />
        {off ? <span className="go__phrase">Or say: “{phrase}”</span> : phase === "connecting" ? "Cancel" : "End call"}
      </button>
      <div className="talk">
        <p role="status">{off && ended && !error ? "The call has ended." : PHASES[phase]}</p>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {last.length > 0 && (
          <ol aria-label="What was said last">
            {last.map(({ who, text }) => (
              <li key={who}>
                <b>{NAMES[who]}</b> {text}
              </li>
            ))}
          </ol>
        )}
        {off ? (
          <p className="small">
            {/* On a phone, where the button has only its picture. */}
            <b className="talk__phrase" aria-hidden="true">
              Or say: “{phrase}”.{" "}
            </b>
            <span id="talk-privacy">
              Starts a voice call. The audio goes to Voqalize in India, which keeps a transcript. Don’t say anything
              private.
            </span>
          </p>
        ) : (
          phase === "listening" && last.length === 0 && <p className="small">Try: “{phrase}”</p>
        )}
      </div>
      <audio ref={audio} autoPlay hidden />
    </>
  );
}
