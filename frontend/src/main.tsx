import "@fontsource-variable/archivo";
import "@fontsource/ibm-plex-mono/400.css";
import "@fontsource/ibm-plex-mono/500.css";
import "@fontsource/ibm-plex-mono/600.css";
import "./styles/tokens.css";
import "./styles/base.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { httpApi } from "./data/api";
import { ArgusProvider } from "./data/store";

async function start() {
  const fixture = new URLSearchParams(window.location.search).get("fixture") === "1";
  const api = fixture ? (await import("./data/fixtureApi")).fixtureApi : httpApi;
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <ArgusProvider api={api} fixture={fixture}>
        <App />
      </ArgusProvider>
    </StrictMode>,
  );
}

void start();
