// Minimal Austere Host client: start the process, open a session with one host tool, run one turn, close.
// Contract: doc/host_protocol.md. Types: austere/host/protocol.ts (generated).
//
// Run with Node >= 23.6 (or 22.6+ with --experimental-strip-types):
//   node doc/host_example.ts                      # spawns `austere-host`
//   node doc/host_example.ts python -m austere.host
// Environment: AUSTERE_HOST_HOME (session data root), AUSTERE_HOST_PROMPT, plus the model API key.
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type {
  HostEvent,
  HostEvents,
  HostMessage,
  HostMethod,
  HostMethods,
  InteractionRequestedEvent,
  RpcErrorObject,
} from "../austere/host/protocol.ts";

type Params<M extends HostMethod> = Omit<HostMethods[M]["params"], "session_id">;
type HostProcess = Pick<ChildProcessWithoutNullStreams, "stdin" | "stdout">;

class HostClient {
  private nextId = 1;
  private readonly waiting = new Map<number, { resolve: (result: any) => void; reject: (error: Error) => void }>();
  private readonly listeners = new Map<string, Array<(params: any) => void>>();
  private readonly child: HostProcess;
  readonly sessionId: string;

  constructor(child: HostProcess, sessionId: string) {
    this.child = child;
    this.sessionId = sessionId;
    // stdout carries one JSON-RPC message per line and nothing else.
    createInterface({ input: child.stdout }).on("line", (line) => this.dispatch(JSON.parse(line) as HostMessage));
  }

  on<E extends HostEvent>(event: E, listener: (params: HostEvents[E]) => void): void {
    this.listeners.set(event, [...(this.listeners.get(event) ?? []), listener]);
  }

  once<E extends HostEvent>(event: E): Promise<HostEvents[E]> {
    return new Promise((resolve) => {
      let fired = false;
      this.on(event, (params) => {
        if (!fired) {
          fired = true;
          resolve(params);
        }
      });
    });
  }

  call<M extends HostMethod>(method: M, params: Params<M>): Promise<HostMethods[M]["result"]> {
    const id = this.nextId++;
    const message = { jsonrpc: "2.0", id, method, params: { session_id: this.sessionId, ...params } };
    return new Promise((resolve, reject) => {
      this.waiting.set(id, { resolve, reject });
      this.child.stdin.write(JSON.stringify(message) + "\n");
    });
  }

  private dispatch(message: HostMessage): void {
    if ("method" in message) {
      for (const listener of this.listeners.get(message.method) ?? []) listener(message.params);
      return;
    }
    const waiter = typeof message.id === "number" ? this.waiting.get(message.id) : undefined;
    if (waiter === undefined) return;
    this.waiting.delete(message.id as number);
    if ("error" in message) {
      const error: RpcErrorObject = message.error;
      waiter.reject(new Error(`${error.data.reason}: ${error.message}`));
    } else {
      waiter.resolve(message.result);
    }
  }
}

// Replace with your UI. Interactions never time out (host tools may declare one); answer, stop the turn, or close.
async function answer(host: HostClient, request: InteractionRequestedEvent): Promise<void> {
  console.error(`[interaction ${request.kind}]`, JSON.stringify(request.request));
  const response =
    request.kind === "host_tool"
      ? { status: "ok", text: new Date().toISOString() } // the declared current_time tool
      : request.kind === "question"
        ? { canceled: true }
        : request.kind === "plan_review"
          ? { action: "reject" }
          : { action: "deny" };
  await host.call("interaction.respond", { interaction_id: request.interaction_id, response } as Params<"interaction.respond">);
}

async function main(): Promise<void> {
  const [command, ...args] = process.argv.length > 2 ? process.argv.slice(2) : ["austere-host"];
  const child = spawn(command, args, { stdio: ["pipe", "pipe", "inherit"] });
  const host = new HostClient(child, "demo-session");
  const ready = await host.once("host.ready");
  console.log(`[host ${ready.host_version}, protocol ${ready.protocol_version}]`);

  host.on("text.delta", (event) => process.stdout.write(event.text));
  host.on("interaction.requested", (event) => void answer(host, event));
  host.on("steer.returned", (event) => console.log(`[returned steers: ${event.texts.join(" | ")}]`));

  const home = process.env.AUSTERE_HOST_HOME ?? join(tmpdir(), "austere-host-demo");
  const opened = await host.call("session.open", {
    config: { home, workspace: process.cwd() },
    // A tool the host implements; the model's calls arrive as host_tool interactions.
    host_tools: [
      { name: "current_time", description: "Current time as ISO 8601.", schema: { type: "object", properties: {} }, risk: "safe" },
    ],
  });
  console.log(`[session ${opened.state.state}, model ${opened.state.provider}/${opened.state.model}]`);

  // The accepted reply always arrives before the turn's first event.
  const finished = host.once("turn.finished");
  const accepted = await host.call("turn.start", { text: process.env.AUSTERE_HOST_PROMPT ?? "Say hello." });
  const done = await finished;
  console.log(`\n[turn ${done.turn_id === accepted.turn_id ? done.result.status : "?"}/${done.result.finish_reason}]`);

  const closed = await host.call("session.close", {});
  console.log(`[closed saved=${closed.saved}]`);
  child.stdin.end();
}

await main();
