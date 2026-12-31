import { request } from "../data/api";

export type Speaker = "you" | "blackbox";

export interface VoiceCallbacks {
  onFocus(services: string[]): void;
  onLine(who: Speaker, text: string): void;
  /** Whether BLACKBOX is talking now. */
  onSpeaking(speaking: boolean): void;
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

/** The services of a focus command, or null for any other command. Voice can do nothing else on screen. */
export function focusServices(data: { command: string; payload?: unknown }): string[] | null {
  if (data.command !== "focus") return null;
  const services = (data.payload as { services?: unknown } | null | undefined)?.services;
  return Array.isArray(services) ? services.filter((name): name is string => typeof name === "string") : null;
}

/** What to do about a microphone that does not work, for each type of device error. */
export function microphoneMessage(type: string): string {
  if (type === "permissions") {
    return "The browser blocked the microphone. Allow it in the address bar, then press Start talking again.";
  }
  if (type === "not-found") return "No microphone was found. Plug one in, or use the buttons below.";
  if (type === "in-use") return "Another app is using the microphone. Close it, then press Start talking again.";
  return "The microphone does not work here. Everything also works with the buttons below.";
}

/**
 * Starts one voice call. The secret key stays on the BLACKBOX server.
 * The libraries load only now, after the person pressed Start talking.
 */
export async function startVoice(
  audio: HTMLAudioElement,
  on: VoiceCallbacks,
  signal: AbortSignal,
): Promise<VoiceCall> {
  const [{ PipecatClient, RTVIEvent }, { createVoqalizeTransport, VoqalizeMediaManager }, body] = await Promise.all([
    import("@pipecat-ai/client-js"),
    import("@voqalize/client-transport"),
    request<unknown>("/api/voice/session", {}),
  ]);
  if (!isConnectBody(body)) throw new Error("The voice service sent a reply BLACKBOX does not understand.");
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
    const services = focusServices(data);
    if (services) on.onFocus(services);
  });
  client.on(RTVIEvent.UserTranscript, (data) => {
    if (data.final) on.onLine("you", data.text);
  });
  client.on(RTVIEvent.BotOutput, (data) => {
    if (data.output_type === "sentence") on.onLine("blackbox", data.text);
  });
  client.on(RTVIEvent.BotStartedSpeaking, () => on.onSpeaking(true));
  client.on(RTVIEvent.BotStoppedSpeaking, () => on.onSpeaking(false));
  client.on(RTVIEvent.DeviceError, (error) => on.onError(microphoneMessage(error.type)));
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
