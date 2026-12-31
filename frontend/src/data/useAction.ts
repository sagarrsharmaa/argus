import { useRef, useState } from "react";
import { ApiError } from "./api";

export type ActionName = "break" | "choose" | "pause" | "reset" | "investigate" | "discover" | "approve" | "decline";

export interface Action {
  /** The request under way, or null. */
  pending: ActionName | null;
  /** What went wrong with the last request, and which one it was. */
  error: { name: ActionName; message: string; code: string | null } | null;
  /** Sends one request at a time. Resolves to whether it worked. */
  run(name: ActionName, send: () => Promise<unknown>): Promise<boolean>;
  clearError(): void;
}

export function useAction(): Action {
  const [pending, setPending] = useState<ActionName | null>(null);
  const [error, setError] = useState<Action["error"]>(null);
  // A second click can come before the page has drawn the first one.
  const busy = useRef(false);

  const run = async (name: ActionName, send: () => Promise<unknown>) => {
    if (busy.current) return false;
    busy.current = true;
    setPending(name);
    setError(null);
    try {
      await send();
      return true;
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "That did not work.";
      const code = cause instanceof ApiError ? cause.code : null;
      setError({ name, code, message: code === "faults_active" ? `${message} Press Start over to begin again.` : message });
      return false;
    } finally {
      busy.current = false;
      setPending(null);
    }
  };
  return { pending, error, run, clearError: () => setError(null) };
}
