import { useEffect, useRef, useState } from "react";
import { App } from "../App";
import { StoryView } from "./Story";
import { useStory } from "./useStory";

const EXPERT = "#expert";
/** Links inside the expert view also change the hash. They must not leave it. */
const staysInExpert = (hash: string) => hash === EXPERT || hash === "#attack-box";

/** The story is the first screen. The address decides, so the browser's Back button also works. */
export function Root() {
  const story = useStory();
  const [expert, setExpert] = useState(() => window.location.hash === EXPERT);

  const wasExpert = useRef(expert);
  useEffect(() => {
    if (expert) wasExpert.current = true;
  }, [expert]);

  useEffect(() => {
    const follow = () => {
      const { hash } = window.location;
      setExpert((now) => (now ? staysInExpert(hash) : hash === EXPERT));
    };
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);

  const show = (next: boolean) => {
    window.location.hash = next ? EXPERT : "";
    setExpert(next);
    window.scrollTo?.(0, 0);
  };

  if (!expert) return <StoryView story={story} returning={wasExpert.current} onExpert={() => show(true)} />;
  return (
    <div className="expert">
      <div className="expert__bar">
        <button type="button" className="btn btn--primary" lang={story.lang} autoFocus onClick={() => show(false)}>
          {story.t.tools.toStory}
        </button>
      </div>
      <App />
    </div>
  );
}
