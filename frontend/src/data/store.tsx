import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { EvaluationReport, Health, Incident, IncidentSummary, Injection } from "../types";
import { findActiveRun, rememberRun, type ActiveRun } from "./activeRun";
import { analysisReducer, idleAnalysis, type AnalysisState } from "./analysis";
import { ApiError, type Api } from "./api";
import type { Manifest } from "./recordedApi";

export type View = "device" | "group";

/**
 * Everything the panels need. Panels take no props: `const { incident, analysis } = useArgus()`.
 * Each is a named export of its own file, such as `export function AttackBox()` in panels/AttackBox.tsx,
 * and draws its own `<section className="panel">`. App only places them.
 * Actions never throw. A failure appears in the matching error field.
 */
export interface Argus {
  fixture: boolean;
  /** True only in the public demo, which replays recorded runs and analyses nothing. */
  recorded: boolean;
  /** What was recorded. Null outside the public demo, and until it has loaded. */
  manifest: Manifest | null;
  health: Health | null;
  incidents: IncidentSummary[];
  incident: Incident | null;
  loadError: string | null;
  selectIncident(id: string): void;

  analysis: AnalysisState;
  runAnalysis(injection: Injection | null, compare: boolean): Promise<void>;
  /** Set when a run was refused because an earlier one is unfinished. Shows that one instead. */
  showActiveRun: (() => void) | null;

  decisionError: string | null;
  /** Only ever call this from a click by a person. Never from voice. */
  decide(action: "approve" | "reject", operator: string): Promise<void>;

  view: View;
  setView(view: View): void;
  /** Claim, event and device IDs lit up across the whole screen. */
  highlight: ReadonlySet<string>;
  setHighlight(ids: Iterable<string>): void;

  evaluation: EvaluationReport | null;
  evaluationError: string | null;
  loadEvaluation(): Promise<void>;
}

const ArgusContext = createContext<Argus | null>(null);

export function useArgus(): Argus {
  const value = useContext(ArgusContext);
  if (!value) throw new Error("useArgus must be used inside ArgusProvider");
  return value;
}

const messageOf = (error: unknown) => (error instanceof Error ? error.message : "Something went wrong.");

interface ProviderProps {
  children: ReactNode;
  api: Api;
  fixture?: boolean;
  /** Given only by the public demo. */
  loadManifest?: () => Promise<Manifest>;
}

export function ArgusProvider({ children, api, fixture = false, loadManifest }: ProviderProps) {
  const recorded = loadManifest !== undefined;
  const [manifest, setManifest] = useState<Manifest | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [incident, setIncident] = useState<Incident | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [analysis, dispatch] = useReducer(analysisReducer, idleAnalysis);
  const [blockedBy, setBlockedBy] = useState<ActiveRun | null>(null);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const [view, setView] = useState<View>("device");
  const [highlight, setHighlightSet] = useState<ReadonlySet<string>>(new Set());
  const [evaluation, setEvaluation] = useState<EvaluationReport | null>(null);
  const [evaluationError, setEvaluationError] = useState<string | null>(null);

  const stopStream = useRef<() => void>(() => {});
  /** Increases on every new run or incident, so late replies from an old one are dropped. */
  const runId = useRef(0);
  const deciding = useRef(false);

  const setHighlight = useCallback((ids: Iterable<string>) => setHighlightSet(new Set(ids)), []);

  const abandonRun = useCallback(() => {
    runId.current += 1;
    stopStream.current();
    stopStream.current = () => {};
  }, []);

  /** Listens to a run. The server replays it from the start, so joining late shows everything. */
  const follow = useCallback(
    (id: string) => {
      const run = runId.current;
      const current = () => run === runId.current;
      dispatch({ type: "created", id });
      stopStream.current = api.stream(
        id,
        (event) => current() && dispatch({ type: "stream", event }),
        (message) => current() && dispatch({ type: "error", message }),
      );
    },
    [api],
  );

  const rejoin = useCallback(
    ({ id, injection, compare }: ActiveRun) => {
      abandonRun();
      setBlockedBy(null);
      dispatch({ type: "requested", injection, compare });
      follow(id);
    },
    [abandonRun, follow],
  );

  useEffect(() => {
    let active = true;
    Promise.all([api.health(), api.incidents(), findActiveRun(api), loadManifest?.() ?? null]).then(
      ([nextHealth, list, unfinished, nextManifest]) => {
        if (!active) return;
        setManifest(nextManifest);
        setHealth(nextHealth);
        setIncidents(list);
        const first = list.find((item) => item.id === unfinished?.incidentId) ?? list[0];
        if (first) setSelectedId(first.id);
        else setLoadError("The server has no incidents yet. Run: uv run python -m argus.incidents");
      },
      (error: unknown) => active && setLoadError(messageOf(error)),
    );
    return () => {
      active = false;
    };
  }, [api, loadManifest]);

  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    abandonRun();
    dispatch({ type: "reset" });
    setIncident(null);
    setLoadError(null);
    setBlockedBy(null);
    setDecisionError(null);
    setHighlight([]);
    Promise.all([api.incident(selectedId), findActiveRun(api)]).then(
      ([next, unfinished]) => {
        if (!active) return;
        setIncident(next);
        if (unfinished?.incidentId === next.id) rejoin(unfinished);
      },
      (error: unknown) => active && setLoadError(messageOf(error)),
    );
    return () => {
      active = false;
      abandonRun();
    };
  }, [api, selectedId, abandonRun, rejoin, setHighlight]);

  const incidentId = incident?.id ?? null;

  const runAnalysis = useCallback(
    async (injection: Injection | null, compare: boolean) => {
      if (!incidentId) return;
      abandonRun();
      const run = runId.current;
      const current = () => run === runId.current;
      setBlockedBy(null);
      setDecisionError(null);
      setHighlight([]);
      dispatch({ type: "requested", injection, compare });
      try {
        const { analysis_id } = await api.startAnalysis({ incident_id: incidentId, injection, compare });
        if (!fixture && !recorded) rememberRun(analysis_id, compare); // before the check: the server runs it either way
        if (current()) follow(analysis_id);
      } catch (error) {
        if (!current()) return;
        dispatch({ type: "error", message: messageOf(error) });
        if (!(error instanceof ApiError) || error.code !== "busy") return;
        const unfinished = await findActiveRun(api);
        if (current()) setBlockedBy(unfinished);
      }
    },
    [api, fixture, recorded, incidentId, abandonRun, follow, setHighlight],
  );

  const showActiveRun = useMemo(() => {
    if (!blockedBy) return null;
    return () => (blockedBy.incidentId === incidentId ? rejoin(blockedBy) : setSelectedId(blockedBy.incidentId));
  }, [blockedBy, incidentId, rejoin]);

  const analysisId = analysis.id;
  const proposalId = analysis.containment?.proposal_id ?? null;

  const decide = useCallback(
    async (action: "approve" | "reject", operator: string) => {
      if (!analysisId || !proposalId || deciding.current) return;
      const run = runId.current;
      deciding.current = true;
      setDecisionError(null);
      try {
        const containment = await api.decide(analysisId, {
          proposal_id: proposalId,
          action,
          operator,
          confirm: true,
        });
        if (run === runId.current) dispatch({ type: "decided", containment });
      } catch (error) {
        if (run === runId.current) setDecisionError(messageOf(error));
      } finally {
        deciding.current = false;
      }
    },
    [api, analysisId, proposalId],
  );

  const loadEvaluation = useCallback(async () => {
    setEvaluationError(null);
    try {
      setEvaluation(await api.evaluation());
    } catch (error) {
      setEvaluationError(messageOf(error));
    }
  }, [api]);

  const value = useMemo<Argus>(
    () => ({
      fixture,
      recorded,
      manifest,
      health,
      incidents,
      incident,
      loadError,
      selectIncident: setSelectedId,
      analysis,
      runAnalysis,
      showActiveRun,
      decisionError,
      decide,
      view,
      setView,
      highlight,
      setHighlight,
      evaluation,
      evaluationError,
      loadEvaluation,
    }),
    [
      fixture,
      recorded,
      manifest,
      health,
      incidents,
      incident,
      loadError,
      analysis,
      runAnalysis,
      showActiveRun,
      decisionError,
      decide,
      view,
      highlight,
      setHighlight,
      evaluation,
      evaluationError,
      loadEvaluation,
    ],
  );

  return <ArgusContext.Provider value={value}>{children}</ArgusContext.Provider>;
}
