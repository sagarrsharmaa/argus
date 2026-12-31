import { useCallback, useRef, useState } from "react";
import { Approve, ApproveDetails, Decision, OfferNote } from "./case/Approve";
import { FixDetails, FixWall } from "./case/Fixes";
import { currentStep, isOpen, isReached, messageOf, phraseOf, STEPS, type StepId } from "./case/flow";
import { verdict } from "./case/live";
import { Recovery, RecoveryDetails } from "./case/Recovery";
import { searchMessage, weaknessToTry } from "./case/weakness";
import { Chips, Steps, Why, WhyDetails } from "./case/Why";
import type { ShopState } from "./contract";
import { httpApi, type Api } from "./data/api";
import { useAction } from "./data/useAction";
import { useShop, type Connection } from "./data/useShop";
import { clock, faultLabel, problemName } from "./format";
import { Events } from "./history/Events";
import { History } from "./history/History";
import { SystemMap } from "./map/SystemMap";
import { Controls } from "./panels/Controls";
import { Details } from "./panels/Details";
import { Discover, DiscoverDetails } from "./panels/Discover";
import { Headline, withoutPicture, type TakeFocus } from "./panels/Headline";
import { Loop } from "./panels/Loop";
import { NextStep } from "./panels/NextStep";
import { Talk } from "./panels/Talk";
import { ShopPicture } from "./picture/ShopPicture";
import "./app.css";
import "./case/case.css";

interface TopProps {
  state: ShopState | null;
  connection: Connection;
  children: React.ReactNode;
}

function Top({ state, connection, children }: TopProps) {
  const note = connection === "lost" ? "Not connected" : state && !state.running ? "Paused" : "";
  return (
    <header className="top">
      <div className="column top__row">
        <p className="top__name">BLACKBOX</p>
        <p className="top__simulated">Simulated shop. Nothing real is touched.</p>
        {note && <p className="top__note">{note}</p>}
        {children}
      </div>
    </header>
  );
}

export function App({ api = httpApi }: { api?: Api }) {
  const { system, health, state, storms, connection } = useShop(api);
  const action = useAction();
  const [focused, setFocused] = useState<string[]>([]);
  const [picked, setPicked] = useState<{ step: StepId; during: string } | null>(null);
  /** The furthest step that the person opened, in the story it belongs to. */
  const [furthest, setFurthest] = useState({ story: "", place: 0 });
  const takeFocus = useRef<TakeFocus>(null);
  const live = connection === "live";

  const found = state?.case ?? null;
  const current = currentStep(state);
  const story = `${state?.run_id} ${found?.id}`;
  // A step that the person opened stays open until the shop is changed or the next story begins.
  const during = `${story} ${current}`;
  const shown = picked?.during === during && isReached(picked.step, found) ? picked.step : current;
  const opened = Math.max(STEPS.indexOf(current), furthest.story === story ? furthest.place : 0);
  const show = (step: StepId) => {
    if (step !== shown) takeFocus.current = "always";
    setPicked({ step, during });
    setFurthest({ story, place: Math.max(opened, STEPS.indexOf(step)) });
  };
  const leave = () => {
    takeFocus.current = "if lost";
  };

  const focus = useCallback(
    (names: string[]) => setFocused(names.filter((name) => system?.services.some((service) => service.name === name))),
    [system],
  );

  const now = state && system ? messageOf(state, shown, system, storms) : null;
  const message = withoutPicture(state, connection) ?? now ?? { title: "Connecting to the simulated shop.", text: "" };
  const offer = shown === "approve" && state && found?.proposal && isOpen(found, state.t_s) ? found.proposal : null;
  const outcome = state && verdict(state);
  // Where the page is now, not a step that was opened again to look back.
  const isNow = shown === current;
  const weakness = state && isNow ? weaknessToTry(state) : null;
  /** The title is about a search, so the picture is the shop and not what came of the last fix. */
  const searched = weakness ?? (state && isNow ? searchMessage(state) : null);
  // A refused decision is shown next to the decision.
  const refused = action.error?.name === "approve" || action.error?.name === "decline" ? null : action.error;

  return (
    <div className={live && state?.running ? "app is-moving" : "app"}>
      <Top state={state} connection={connection}>
        <Controls api={api} action={action} system={system} health={health} state={state} live={live} />
      </Top>
      <main className="column">
        <Loop
          shown={shown}
          isOpened={(step) => STEPS.indexOf(step) <= opened && isReached(step, found)}
          onShow={show}
        />
        <Headline message={message} step={shown} takeFocus={takeFocus} />
        {state && system && (
          <>
            <div className={live ? "stage" : "stage is-old"}>
              {(shown === "break" || searched) && (
                <>
                  <ShopPicture state={state} system={system} />
                  {weakness && (
                    <Chips
                      title="Together:"
                      names={weakness.faults.map((fault, i) => problemName(system, fault) ?? weakness.parts[i] ?? fault.kind)}
                    />
                  )}
                  {state.active_faults.length > 0 && (
                    <Chips
                      title="Going wrong now:"
                      names={state.active_faults.map((fault) => problemName(system, fault) ?? faultLabel(system.faults, fault))}
                    />
                  )}
                </>
              )}
              {found && shown === "why" && <Why found={found} state={state} system={system} />}
              {found && shown === "fixes" && <FixWall found={found} system={system} />}
              {found?.proposal && shown === "approve" && <Approve found={found} proposal={found.proposal} state={state} />}
              {found?.recovery && outcome && shown === "prove" && !searched && (
                <Recovery
                  recovery={found.recovery}
                  verdict={outcome}
                  state={state}
                  system={system}
                  storms={storms}
                  canSearch={Boolean(api.canDiscover) && state.discovery !== undefined}
                />
              )}
            </div>
            <Details
              key={shown}
              beside={isNow && <Discover api={api} action={action} state={state} live={live} />}
            >
              {isNow && <DiscoverDetails state={state} />}
              {found && shown === "why" && <WhyDetails key={found.id} found={found} focused={focused} />}
              {found && shown === "fixes" && <FixDetails found={found} />}
              {found?.proposal && shown === "approve" && (
                <ApproveDetails found={found} proposal={found.proposal} now={state.t_s} />
              )}
              {shown !== "break" && shown !== "prove" && (
                <p className="small">Shop time runs {state.speed} times as fast as real time.</p>
              )}
              {(shown === "break" || shown === "prove") && (
                <>
                  {found?.recovery && shown === "prove" && <RecoveryDetails recovery={found.recovery} state={state} />}
                  {found?.status === "investigating" && (
                    <section>
                      <h2>What it is doing</h2>
                      <Steps found={found} />
                    </section>
                  )}
                  <section>
                    <h2>The parts of the shop</h2>
                    <SystemMap
                      system={system}
                      state={state}
                      moving={live && state.running}
                      focused={focused}
                      onFocus={focus}
                    />
                  </section>
                  <History history={state.history} events={state.events} fixedAt={found?.recovery?.applied_at_s ?? null} />
                  <Events events={state.events} />
                  <p className="small">
                    Shop time {clock(state.t_s)}. It runs {state.speed} times as fast as real time.
                    {health && !health.ai.ai && " No AI model is connected. Answers follow fixed rules."}
                  </p>
                </>
              )}
            </Details>
          </>
        )}
        <div className="go">
          {offer ? (
            <Decision
              key={`${offer.id} ${offer.revision}`}
              proposal={offer}
              live={live}
              api={api}
              action={action}
              onDecide={leave}
            />
          ) : now?.button ? (
            <NextStep
              api={api}
              action={action}
              system={system}
              live={live}
              button={now.button}
              onShow={show}
              onSend={leave}
            />
          ) : (
            now && live && <p className="go__wait">Nothing to press now. Just watch.</p>
          )}
          {found && shown === "approve" && <OfferNote key={story} found={found} offer={offer} action={action} />}
          {health?.voice.configured && (
            <Talk
              reachable={live}
              phrase={now?.button?.does === "resume" ? "Go on" : phraseOf(state, shown)}
              onFocus={focus}
            />
          )}
          {refused && (
            <p className="error" role="alert">
              {refused.message}
            </p>
          )}
        </div>
      </main>
    </div>
  );
}
