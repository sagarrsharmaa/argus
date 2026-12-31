import "@fontsource-variable/archivo/wdth.css";
import "../styles/tokens.css";
import "../styles/base.css";
import "./public.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "../App";
import type { Api } from "../data/api";
import { browserApi, type Boot } from "./browserApi";

/** Both are set by scripts/build-public.mjs.The link is empty if there is no video. */
const DOWNLOAD_BYTES = Number(import.meta.env.VITE_DOWNLOAD_BYTES);
const VIDEO_URL: string = import.meta.env.VITE_VIDEO_URL ?? "";

/** With one decimal, so that it moves on a slow connection too. */
const megabytes = (bytes: number) => (bytes / 1e6).toFixed(1);

function Note() {
  return (
    <p className="public-note">
      Public copy: your own practice shop, running in this tab. Fixed rules, no AI, no voice.
      {VIDEO_URL && (
        <>
          {" "}
          <a href={VIDEO_URL} target="_blank" rel="noopener noreferrer">
            Watch the full version (video)
          </a>
        </>
      )}{" "}
      <a className="public-note__small" href="/licences.txt" target="_blank" rel="noreferrer">
        Licences
      </a>
    </p>
  );
}

function Loading({ loaded }: { loaded: number }) {
  const all = loaded >= DOWNLOAD_BYTES * 0.98; // the last report can be a little short
  return (
    <main className="boot">
      <h1>Building your shop</h1>
      <label htmlFor="boot-progress">
        {all
          ? "Everything is here. Opening the shop, which takes up to half a minute in some browsers."
          : `Downloaded ${megabytes(loaded)} of ${megabytes(DOWNLOAD_BYTES)} MB.`}
      </label>
      {/* Without a value it moves by itself: nobody knows how long the start takes. */}
      <progress key={String(all)} id="boot-progress" max={DOWNLOAD_BYTES} value={all ? undefined : loaded} />
      <p className="small">The next visit is faster.</p>
    </main>
  );
}

function Ended({ title, text, button }: { title: string; text: string; button: string }) {
  return (
    <main className="boot" role="alert">
      <h1>{title}</h1>
      <p>{text}</p>
      <button type="button" className="btn btn--primary" onClick={() => location.reload()}>
        {button}
      </button>
    </main>
  );
}

function Page({ boot, api }: { boot: Boot; api: Api }) {
  return (
    <>
      <Note />
      {boot.status === "loading" && <Loading loaded={boot.loaded} />}
      {boot.status === "ready" && <App api={api} />}
      {boot.status === "failed" && (
        <Ended
          title="The shop could not start in this browser."
          text="Check the internet connection and try again. If that does not help, use a current version of Chrome, Edge or Safari."
          button="Try again"
        />
      )}
      {boot.status === "stopped" && (
        <Ended
          title="The shop in this tab has stopped."
          text="It cannot go on from here, but a new one is ready in a moment."
          button="Open a new shop"
        />
      )}
    </>
  );
}

const root = createRoot(document.getElementById("root")!);
const show = (boot: Boot) =>
  root.render(
    <StrictMode>
      <Page boot={boot} api={api} />
    </StrictMode>,
  );
const api = browserApi(new Worker(new URL("./worker.ts", import.meta.url), { type: "module" }), show);
show({ status: "loading", loaded: 0 });
