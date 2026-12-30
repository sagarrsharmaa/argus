import "@fontsource-variable/archivo";
import "@fontsource-variable/baloo-2";
import "@fontsource/ibm-plex-mono/400.css";
import "@fontsource/ibm-plex-mono/500.css";
import "@fontsource/ibm-plex-mono/600.css";
import "./styles/tokens.css";
import "./styles/base.css";
import { StrictMode, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { httpApi } from "./data/api";
import { ArgusProvider } from "./data/store";
import { Root } from "./story/Root";

type Source = Omit<ComponentProps<typeof ArgusProvider>, "children">;

async function chooseSource(): Promise<Source> {
  // Settled at build time, so the public bundle has no server client and no fixture.
  if (import.meta.env.VITE_RECORDED === "1") {
    const api = (await import("./data/recordedApi")).createRecordedApi();
    return { api, loadManifest: api.manifest };
  }
  const fixture = new URLSearchParams(window.location.search).get("fixture") === "1";
  return { api: fixture ? (await import("./data/fixtureApi")).fixtureApi : httpApi, fixture };
}

async function start() {
  const source = await chooseSource();
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <ArgusProvider {...source}>
        <Root />
      </ArgusProvider>
    </StrictMode>,
  );
}

void start();
