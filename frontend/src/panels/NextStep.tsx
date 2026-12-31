import type { Message, StepId } from "../case/flow";
import type { SystemInfo } from "../contract";
import type { Api } from "../data/api";
import type { Action } from "../data/useAction";

interface Props {
  api: Api;
  action: Action;
  system: SystemInfo | null;
  live: boolean;
  button: NonNullable<Message["button"]>;
  onShow(step: StepId): void;
  /** Called when a request is on its way: the pressed button goes away with the answer. */
  onSend(): void;
}

/** The one obvious thing to do now. */
export function NextStep({ api, action, system, live, button, onShow, onSend }: Props) {
  const scenario = system?.scenarios[0];
  const press = () => {
    if (button.does === "break it") {
      const { faults } = button;
      onSend();
      if (faults) void action.run("break", () => api.break({ faults }));
      else if (scenario) void action.run("break", () => api.break({ scenario: scenario.id }));
    } else if (button.does === "investigate") {
      onSend();
      void action.run("investigate", () => api.investigate());
    } else if (button.does === "resume") {
      onSend();
      void action.run("pause", () => api.control("resume"));
    } else {
      onShow(button.does);
    }
  };
  return (
    <button
      type="button"
      className="btn btn--primary go__main"
      disabled={!live || !system || action.pending !== null}
      onClick={press}
    >
      {button.label}
    </button>
  );
}
