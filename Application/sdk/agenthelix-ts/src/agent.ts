/**
 * The agent contract, for a service with `agent: true` in helix.yaml, so orchestration chat can talk to it.
 *
 *   POST /invoke  {"input", "session_id", "user": {"id", "email", "name", "person_id"}}  ->  {"output"}
 *   POST /stream  same body  ->  text/event-stream of {"type": "token", "text"} ... {"type": "end", "output"}
 *
 * The platform calls with `Authorization: Bearer <this app's key>`; refuse anything else (these paths skip sign-in).
 * With Express:
 *
 *   app.post("/invoke", async (req, res) => {
 *     if (!agent.authorized(req.headers.authorization)) return res.sendStatus(401);
 *     res.json({ output: await answer(req.body.input, agent.caller(req.body)) });
 *   });
 *   app.post("/stream", async (req, res) => {
 *     if (!agent.authorized(req.headers.authorization)) return res.sendStatus(401);
 *     res.type("text/event-stream");
 *     for await (const event of agent.events(answerPieces(req.body.input))) res.write(event);
 *     res.end();
 *   });
 */
import { createHash, timingSafeEqual } from "node:crypto";

/** Who is asking, as the platform sent it. */
export interface Caller { id?: string; email?: string; name?: string; person_id?: string }

const digest = (text: string) => createHash("sha256").update(text).digest();

/** True only for `Bearer <HELIX_API_KEY>`; always false when the app has no key. */
export function authorized(authorization: string | null | undefined): boolean {
  const key = process.env.HELIX_API_KEY ?? "";
  return Boolean(key) && timingSafeEqual(digest(authorization ?? ""), digest(`Bearer ${key}`));
}

/** Who is asking, or null when nobody is (a trigger, a scheduled run). Trust it only after `authorized(...)`: only
 * the platform holds this app's key. */
export function caller(body: { user?: Caller | null } | null | undefined): Caller | null {
  const user = body?.user ?? {};
  return Object.values(user).some(Boolean) ? user : null;
}

/** The /stream body: one token event per piece, then the end event with the whole answer (an error event if the
 * pieces fail, instead of cutting the stream). */
export async function* events(pieces: Iterable<string> | AsyncIterable<string>): AsyncGenerator<string> {
  const parts: string[] = [];
  const event = (value: unknown) => `data: ${JSON.stringify(value)}\n\n`;
  try {
    for await (const piece of pieces) {
      parts.push(piece);
      yield event({ type: "token", text: piece });
    }
    yield event({ type: "end", output: parts.join("") });
  } catch (exc) {
    yield event({ type: "error", message: exc instanceof Error ? exc.message : String(exc) });
  }
}
