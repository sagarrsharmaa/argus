import { request } from "../data/api";
import type { VoiceSessionRequest } from "../types";

export interface VoiceCallbacks {
  onHighlight(ids: string[]): void;
  onLine(who: "you" | "argus", text: string): void;
  onEnded(): void;
  onError(message: string): void;
}

export interface VoiceCall {
  stop(): Promise<void>;
}

interface ConnectBody {
  webrtc_request_params: { endpoint: string; headers?: Record<string, string> };
}

function isConnectBody(body: unknown): body is ConnectBody {
  const params = (body as Partial<ConnectBody> | null)?.webrtc_request_params;
  return typeof params?.endpoint === "string";
}

/** The IDs of a highlight command, or null for any other command. Voice can do nothing else on screen. */
export function highlightIds(data: { command: string; payload?: unknown }): string[] | null {
  if (data.command !== "highlight") return null;
  const ids = (data.payload as { ids?: unknown } | null | undefined)?.ids;
  return Array.isArray(ids) ? ids.filter((id): id is string => typeof id === "string") : null;
}

/**
 * Starts one read-only voice call. The secret key stays on the ARGUS server.
 * The libraries load only now, after the person pressed Start.
 */
export async function startVoice(
  analysisId: string,
  audio: HTMLAudioElement,
  on: VoiceCallbacks,
  signal: AbortSignal,
): Promise<VoiceCall> {
  const payload: VoiceSessionRequest = { analysis_id: analysisId };
  const [{ PipecatClient, RTVIEvent }, { createVoqalizeTransport, VoqalizeMediaManager }, body] = await Promise.all([
    import("@pipecat-ai/client-js"),
    import("@voqalize/client-transport"),
    request<unknown>("/api/voice/session", payload),
  ]);
  if (!isConnectBody(body)) throw new Error("The voice service sent a reply ARGUS does not understand.");
  signal.throwIfAborted();

  const mediaManager = new VoqalizeMediaManager();
  const unbind = mediaManager.bindOutputElement(audio);
  const client = new PipecatClient({
    transport: createVoqalizeTransport({ mediaManager }),
    enableMic: true,
    enableCam: false,
  });
  client.on(RTVIEvent.TrackStarted, (track, participant) => {
    if (track.kind === "audio" && !participant?.local) audio.srcObject = new MediaStream([track]);
  });
  client.on(RTVIEvent.UICommand, (data) => {
    const ids = highlightIds(data);
    if (ids) on.onHighlight(ids);
  });
  client.on(RTVIEvent.UserTranscript, (data) => {
    if (data.final) on.onLine("you", data.text);
  });
  client.on(RTVIEvent.BotOutput, (data) => {
    if (data.output_type === "sentence") on.onLine("argus", data.text);
  });
  client.on(RTVIEvent.DeviceError, () => on.onError("The microphone is not available. Check the browser permission."));
  client.on(RTVIEvent.Disconnected, () => on.onEnded());

  let stopped = false;
  const stop = async () => {
    if (stopped) return;
    stopped = true;
    signal.removeEventListener("abort", onAbort);
    try {
      if (client.state === "ready") client.disconnectBot();
      await client.disconnect();
    } finally {
      unbind();
      audio.srcObject = null;
    }
  };
  const onAbort = () => void stop().catch(() => {});
  signal.addEventListener("abort", onAbort);
  try {
    await client.connect({
      ...body,
      webrtc_request_params: {
        ...body.webrtc_request_params,
        headers: new Headers(body.webrtc_request_params.headers),
      },
    });
    signal.throwIfAborted();
  } catch (error) {
    await stop().catch(() => {});
    throw error;
  }
  return { stop };
}
