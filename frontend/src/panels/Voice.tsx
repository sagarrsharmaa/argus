import { useEffect, useRef, useState } from "react";
import { useArgus } from "../data/store";
import { InertText } from "./shared";
import { startVoice } from "./voiceSession";

type Phase = "off" | "connecting" | "live";
interface Line {
  who: "you" | "argus";
  text: string;
}
const KEPT_LINES = 20;

/** One call for one analysis. The parent gives it a key, so a new analysis ends the old call. */
function Call({ analysisId }: { analysisId: string | null }) {
  const { incident, analysis, setHighlight } = useArgus();
  const [phase, setPhase] = useState<Phase>("off");
  const [error, setError] = useState<string | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const audio = useRef<HTMLAudioElement>(null);
  const abort = useRef<AbortController | null>(null);

  const known = useRef<ReadonlySet<string>>(new Set());
  useEffect(() => {
    known.current = new Set([
      ...analysis.argus.claims.map((checked) => checked.claim.id),
      ...(incident?.events ?? []).map((event) => event.id),
      ...(incident?.inventory ?? []).map((item) => item.id),
      ...(incident?.nodes ?? []).map((node) => node.id),
    ]);
  }, [analysis.argus.claims, incident]);

  const end = () => {
    abort.current?.abort();
    abort.current = null;
    setPhase("off");
  };
  useEffect(() => () => abort.current?.abort(), []);

  const start = async () => {
    if (!analysisId || !audio.current || abort.current) return;
    const controller = new AbortController();
    abort.current = controller;
    const { signal } = controller;
    const fail = (message: string) => {
      if (signal.aborted) return;
      setError(message);
      end();
    };
    setError(null);
    setLines([]);
    setPhase("connecting");
    try {
      await startVoice(
        analysisId,
        audio.current,
        {
          onHighlight: (ids) => {
            const usable = ids.filter((id) => known.current.has(id));
            if (!signal.aborted && usable.length > 0) setHighlight(usable);
          },
          onLine: (who, text) => {
            if (!signal.aborted) setLines((old) => [...old, { who, text }].slice(-KEPT_LINES));
          },
          onEnded: () => fail("The voice call ended."),
          onError: fail,
        },
        signal,
      );
      if (!signal.aborted) setPhase("live");
    } catch (cause) {
      fail(cause instanceof Error ? cause.message : "The voice call could not start.");
    }
  };

  return (
    <>
      <p className="muted">
        Your microphone audio is sent to Voqalize, an outside service. ARGUS asks it not to record. Voice can explain
        and highlight, but it can never approve containment.
      </p>
      <div className="actions">
        {phase === "off" ? (
          <button type="button" className="btn" disabled={!analysisId} onClick={() => void start()}>
            Start voice
          </button>
        ) : (
          <button type="button" className="btn" onClick={end}>
            {phase === "connecting" ? "Cancel" : "End call"}
          </button>
        )}
        <span role="status" className="muted">
          {phase === "connecting" && "Connecting…"}
          {phase === "live" && "Live. Ask why ARGUS decided this."}
          {phase === "off" && !analysisId && "Run an investigation first."}
        </span>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {lines.length > 0 && (
        <ol className="voice__lines" aria-label="Transcript">
          {lines.map((line, i) => (
            <li key={i}>
              <b>{line.who === "you" ? "You" : "ARGUS"}</b> <InertText>{line.text}</InertText>
            </li>
          ))}
        </ol>
      )}
      <audio ref={audio} autoPlay hidden />
    </>
  );
}

/** Read-only by design: this file and voiceSession.ts have no way to approve containment. */
export function Voice() {
  const { health, analysis, loadError, recorded } = useArgus();
  const voice = health?.voice;
  const analysisId = analysis.argus.result ? analysis.id : null;
  if (recorded) {
    return (
      <section className="panel voice" aria-label="Voice analyst">
        <div className="panel__head">
          <h2 className="panel__title">Ask by voice</h2>
          <span className="badge badge--review">Unavailable here</span>
        </div>
        <p className="muted">Voice is not part of the public demo. It belongs to the live laptop version.</p>
      </section>
    );
  }
  return (
    <section className="panel voice" aria-label="Voice analyst">
      <div className="panel__head">
        <h2 className="panel__title">Ask by voice</h2>
        <span className="badge">Read-only</span>
        {voice && !voice.configured && <span className="badge badge--review">Not configured</span>}
      </div>
      {!voice && <p className="empty">{loadError ? "Voice status is unknown." : "Checking voice…"}</p>}
      {voice && !voice.configured && (
        <>
          <p>Voice is off. Everything else works without it.</p>
          <p className="muted">
            Server says: {voice.reason}. Add the missing values to <code className="mono">.env</code> and restart the
            API.
          </p>
        </>
      )}
      {/* The first test is settled at build time, which keeps the voice code out of the public bundle. */}
      {import.meta.env.VITE_RECORDED !== "1" && voice?.configured && <Call key={analysisId ?? "none"} analysisId={analysisId} />}
    </section>
  );
}
