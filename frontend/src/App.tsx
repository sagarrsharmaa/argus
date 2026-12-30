import { useState } from "react";
import { useArgus } from "./data/store";
import { EvaluationDialog } from "./evaluation/Evaluation";
import { GraphPanel } from "./graph/Graph";
import { Approval } from "./panels/Approval";
import { AttackBox } from "./panels/AttackBox";
import { Evidence } from "./panels/Evidence";
import { SideBySide } from "./panels/SideBySide";
import { Voice } from "./panels/Voice";
import { Timeline } from "./timeline/Timeline";
import "./app.css";

function Header({ onEvaluation }: { onEvaluation: () => void }) {
  const { health, incidents, incident, selectIncident } = useArgus();
  return (
    <header className="top">
      <div className="top__brand">
        <svg width="34" height="30" viewBox="0 0 34 30" aria-hidden="true">
          <path d="M17 6 6 24h22Z" fill="none" stroke="var(--danger)" strokeWidth="2.5" />
          <circle cx="17" cy="6" r="5" />
          <circle cx="6" cy="24" r="5" />
          <circle cx="28" cy="24" r="5" />
        </svg>
        <span>ARGUS</span>
      </div>
      <div className="top__incident">
        <h1>{incident?.title ?? "Incident"}</h1>
        {incident && (
          <p>
            {incident.source === "ctu13"
              ? `Recorded traffic, CTU-13 capture ${incident.capture ?? "unknown"}`
              : "Synthetic scenario"}
          </p>
        )}
      </div>
      <div className="top__tools">
        <label>
          <span>Incident</span>
          <select
            className="input"
            value={incident?.id ?? ""}
            disabled={incidents.length === 0}
            onChange={(event) => selectIncident(event.target.value)}
          >
            {!incident && <option value="">None loaded</option>}
            {incidents.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
        </label>
        <p className="top__provider">
          <span>Model</span>
          <b>{health?.provider.label ?? "Unknown"}</b>
        </p>
        <button type="button" className="btn" onClick={onEvaluation}>
          Measured results
        </button>
      </div>
    </header>
  );
}

function Banners() {
  const { fixture, health, incident, loadError, analysis } = useArgus();
  const cached = [analysis.argus, analysis.naive].filter((arm) => arm.result?.from_cache).length;
  return (
    <div className="banners">
      {(fixture || incident?.fixture) && (
        <p className="banner banner--stop">FIXTURE DATA. Made up to build the screen. Nothing here was measured.</p>
      )}
      {health && !health.provider.ai && (
        <p className="banner banner--stop">NO AI. Verdicts come from fixed rules, not from a model.</p>
      )}
      {loadError && (
        <p className="error" role="alert">
          {loadError}
        </p>
      )}
      {incident && (
        <p className="banner">
          <b>What is real:</b> {incident.synthetic_notice}
          {cached > 0 && (
            <span className="badge badge--review">
              {cached === 1 ? "One result" : "Both results"} replayed from cache
            </span>
          )}
        </p>
      )}
    </div>
  );
}

export function App() {
  const [showEvaluation, setShowEvaluation] = useState(false);
  return (
    <div className="app">
      <a className="skip" href="#attack-box">
        Skip to the attack box
      </a>
      <Header onEvaluation={() => setShowEvaluation(true)} />
      <Banners />
      <main className="board">
        <div className="board__network">
          <GraphPanel />
          <Timeline />
        </div>
        <div className="board__case">
          <div className="board__contest">
            <AttackBox />
            <SideBySide />
          </div>
          <div className="board__proof">
            <Evidence />
            <div className="board__act">
              <Approval />
              <Voice />
            </div>
          </div>
        </div>
      </main>
      {showEvaluation && <EvaluationDialog onClose={() => setShowEvaluation(false)} />}
    </div>
  );
}
