import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { test } from "node:test";
import { connectLive, liveAvailable, type LiveState } from "../src/lib/live.ts";

test("a disposed connection cannot revoke the new view or overwrite its status", async t => {
  const window = new EventTarget();
  const document = Object.assign(new EventTarget(), { visibilityState: "visible" });
  const sockets: FakeSocket[] = [];
  const requests: ((value: Response) => void)[] = [];
  const cleanup: (() => void)[] = [];
  t.after(() => { for (const restore of cleanup.reverse()) restore(); });
  class FakeSocket {
    static OPEN = 1;
    readyState = FakeSocket.OPEN;
    onmessage?: (event: { data: string }) => void;
    onclose?: (event: { code: number }) => void;
    constructor() { sockets.push(this); }
    close() { this.readyState = 3; }
    message(value: unknown) { this.onmessage?.({ data: JSON.stringify(value) }); }
  }
  for (const [name, value] of Object.entries({ window, document, location: { origin: "http://localhost" }, WebSocket: FakeSocket })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { value, configurable: true });
    cleanup.push(() => previous ? Object.defineProperty(globalThis, name, previous) : Reflect.deleteProperty(globalThis, name));
  }
  t.mock.method(globalThis, "fetch", () => new Promise<Response>(resolve => requests.push(resolve)));
  let revoked = 0;
  let lost = 0;
  const states: LiveState[] = [];
  window.addEventListener("treffuno:revoke", () => revoked++);
  const begin = (id: string) => connectLive("account", id, () => lost++, state => states.push(state));
  const stopOld = begin("old");
  cleanup.push(stopOld);
  window.dispatchEvent(new Event("focus"));
  assert.equal(requests.length, 1);
  stopOld();

  const stopNew = begin("new");
  cleanup.push(stopNew);
  sockets[1].message({ type: "subscribed", scope: "self", current_revision: 0 });
  assert.equal(requests.length, 2);
  sockets[0].onclose?.({ code: 4401 });
  assert.equal(liveAvailable(), true);
  requests[0](Response.json({ code: "AUTH_REQUIRED" }, { status: 401 }));
  await setImmediate();
  assert.deepEqual(states, ["connecting", "connecting", "live"]);
  assert.equal(liveAvailable(), true);
  assert.equal(revoked, 0);
  assert.equal(lost, 0);

  requests[1](Response.json({ code: "AUTH_REQUIRED" }, { status: 401 }));
  await setImmediate();
  assert.equal(liveAvailable(), false);
  assert.equal(revoked, 1);
  assert.equal(lost, 1);
});
