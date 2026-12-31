import { useEffect, useState } from "react";
import { stormsOf, type Storm } from "../case/live";
import type { Health, ShopState, SystemInfo } from "../contract";
import type { Api } from "./api";

/** connecting: first try. live: pictures arrive. lost: none arrive, and it keeps trying. */
export type Connection = "connecting" | "live" | "lost";

export interface Shop {
  system: SystemInfo | null;
  health: Health | null;
  /** The last picture received. It is old when the connection is not live. */
  state: ShopState | null;
  /** Every time the shop was broken in this run, longer than the server remembers it. */
  storms: Storm[];
  connection: Connection;
}

/** While the shop runs the server sends two pictures a second, so this long without one means the connection is dead. */
export const SILENCE_MS = 5000;
export const RETRY_MS = 2000;

export function useShop(api: Api): Shop {
  const [shop, setShop] = useState<Shop>({ system: null, health: null, state: null, storms: [], connection: "connecting" });

  useEffect(() => {
    let over = false;
    let stopStream = () => {};
    let silence: ReturnType<typeof setTimeout> | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const change = (part: Partial<Shop>) => setShop((old) => ({ ...old, ...part }));

    const lost = () => {
      if (over) return;
      clearTimeout(silence);
      stopStream();
      change({ connection: "lost" });
      retry = setTimeout(() => void connect(), RETRY_MS);
    };
    const listenForSilence = () => {
      clearTimeout(silence);
      silence = setTimeout(lost, SILENCE_MS);
    };
    const connect = async () => {
      try {
        const [system, health] = await Promise.all([
          api.system(),
          // Health only describes voice and AI. The shop works without it.
          api.health().catch(() => null),
        ]);
        if (over) return;
        change({ system, health });
      } catch {
        lost();
        return;
      }
      listenForSilence();
      stopStream = api.stream((state) => {
        if (over) return;
        // A paused shop has nothing new to send.
        if (state.running) listenForSilence();
        else clearTimeout(silence);
        setShop((old) => ({
          ...old,
          state,
          storms: stormsOf(old.state?.run_id === state.run_id ? old.storms : [], state),
          connection: "live",
        }));
      }, lost);
    };

    void connect();
    return () => {
      over = true;
      clearTimeout(silence);
      clearTimeout(retry);
      stopStream();
    };
  }, [api]);

  return shop;
}
