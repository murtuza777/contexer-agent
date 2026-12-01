// The OpenCode plugin Contexer installs (INT-3), run with a fake OpenCode client and a fake child process.
// tests/test_opencode_plugin.py runs this with `node --test` and CONTEXER_PLUGIN set to a copy of the plugin.
import { test } from "node:test";
import assert from "node:assert/strict";
import { writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const { ContexerPlugin } = await import(pathToFileURL(process.env.CONTEXER_PLUGIN).href);

const DIR = "/work/app";

function fakeClient({ parentID } = {}) {
  const sent = [];
  return {
    sent,
    session: {
      get: async ({ path }) => ({ data: { id: path.id, parentID } }),
      promptAsync: async (request) => {
        sent.push(request);
        return { data: undefined };
      },
    },
  };
}

function answering(answer) {
  const calls = [];
  const run = async (request) => {
    calls.push(request);
    return { stdout: JSON.stringify(answer) + "\n" };
  };
  return { run, calls };
}

const idle = (id) => ({ event: { type: "session.idle", properties: { sessionID: id } } });

test("an idle session whose checks fail gets the failure as its next prompt", async () => {
  const client = fakeClient();
  const { run, calls } = answering({ refuse: true, message: "FAIL [count]: expected 1, actual 2", gave_up: false });
  const hooks = await ContexerPlugin({ client, directory: DIR }, { run });

  await hooks.event(idle("ses_1"));

  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].args.slice(-6), ["hook", "stop", "--agent", "opencode", "--dir", DIR]);
  assert.equal(JSON.parse(calls[0].input).session_id, "ses_1");
  assert.ok(calls[0].timeoutMs > 0);
  assert.equal(client.sent.length, 1);
  assert.equal(client.sent[0].path.id, "ses_1");
  assert.ok(!client.sent[0].body.noReply);
  assert.deepEqual(client.sent[0].body.parts, [{ type: "text", text: "FAIL [count]: expected 1, actual 2" }]);
});

test("an idle session whose checks pass, or that has none, gets nothing", async () => {
  const client = fakeClient();
  const { run, calls } = answering({ refuse: false, message: "", gave_up: false });
  const hooks = await ContexerPlugin({ client, directory: DIR }, { run });

  await hooks.event(idle("ses_1"));

  assert.equal(calls.length, 1);
  assert.equal(client.sent.length, 0);
});

test("when the hook gives up, the person is shown it once and the model is not started", async () => {
  const client = fakeClient();
  const { run } = answering({ refuse: false, message: "The work is NOT proven.", gave_up: true });
  const hooks = await ContexerPlugin({ client, directory: DIR }, { run });

  await hooks.event(idle("ses_1"));

  assert.equal(client.sent.length, 1);
  assert.equal(client.sent[0].body.noReply, true);
  assert.equal(client.sent[0].body.parts[0].text, "The work is NOT proven.");
});

test("two idles while a check runs start one check", async () => {
  const client = fakeClient();
  let finish;
  let started = 0;
  const run = (request) => {
    started += 1;
    return new Promise((resolve) => {
      finish = () => resolve({ stdout: JSON.stringify({ refuse: true, message: "fix it", gave_up: false }) });
    });
  };
  const hooks = await ContexerPlugin({ client, directory: DIR }, { run });

  const first = hooks.event(idle("ses_1"));
  await new Promise((r) => setTimeout(r, 10));
  await hooks.event(idle("ses_1"));
  finish();
  await first;

  assert.equal(started, 1);
  assert.equal(client.sent.length, 1);
});

test("nothing thrown inside the plugin escapes into OpenCode", async () => {
  const broken = {
    session: {
      get: async () => {
        throw new Error("server gone");
      },
      promptAsync: async () => {
        throw new Error("server gone");
      },
    },
  };
  const throwing = async () => {
    throw new Error("spawn exploded");
  };
  const garbage = async () => ({ stdout: "not json" });

  for (const run of [throwing, garbage, answering({ refuse: true, message: "x", gave_up: false }).run]) {
    const hooks = await ContexerPlugin({ client: broken, directory: DIR }, { run });
    await hooks.event(idle("ses_1"));
    await hooks.event({});
    await hooks.event(undefined);
  }
});

test("an event that is not idle does nothing", async () => {
  const client = fakeClient();
  const { run, calls } = answering({ refuse: true, message: "x", gave_up: false });
  const hooks = await ContexerPlugin({ client, directory: DIR }, { run });

  await hooks.event({ event: { type: "session.status", properties: { sessionID: "ses_1", status: { type: "idle" } } } });
  await hooks.event({ event: { type: "message.updated", properties: {} } });

  assert.equal(calls.length, 0);
  assert.equal(client.sent.length, 0);
});

test("a turn the person stopped is not started again", async () => {
  const client = fakeClient();
  const { run, calls } = answering({ refuse: true, message: "x", gave_up: false });
  const hooks = await ContexerPlugin({ client, directory: DIR }, { run });

  await hooks.event({ event: { type: "session.error", properties: { sessionID: "ses_1", error: { name: "MessageAbortedError", data: { message: "aborted" } } } } });
  await hooks.event(idle("ses_1"));
  assert.equal(calls.length, 0);

  await hooks.event(idle("ses_1")); // the next turn that ends on its own is checked again
  assert.equal(calls.length, 1);
});

test("a sub-agent's session is left alone", async () => {
  const client = fakeClient({ parentID: "ses_parent" });
  const { run, calls } = answering({ refuse: true, message: "x", gave_up: false });
  const hooks = await ContexerPlugin({ client, directory: DIR }, { run });

  await hooks.event(idle("ses_child"));

  assert.equal(calls.length, 0);
  assert.equal(client.sent.length, 0);
});

// -- the real child process, with a stand-in for `contexer` ------------------------------------------

const PROJECT = mkdtempSync(join(tmpdir(), "contexer-project-")); // the child runs in it, so it must exist

function fakeContexer(body) {
  const dir = mkdtempSync(join(tmpdir(), "fake-contexer-"));
  const script = join(dir, "contexer.mjs");
  writeFileSync(script, body);
  return [process.execPath, script];
}

test("the plugin runs the command, sends it the session and reads its answer", async () => {
  const command = fakeContexer(
    'let raw = ""; process.stdin.on("data", (c) => (raw += c)); process.stdin.on("end", () => {' +
      ' const sid = JSON.parse(raw).session_id;' +
      ' process.stdout.write(JSON.stringify({ refuse: true, message: "seen " + sid + " " + process.argv.slice(2).join(" "), gave_up: false })); });',
  );
  const client = fakeClient();
  const hooks = await ContexerPlugin({ client, directory: PROJECT }, { command });

  await hooks.event(idle("ses_9"));

  assert.equal(client.sent.length, 1);
  assert.equal(client.sent[0].body.parts[0].text, `seen ses_9 hook stop --agent opencode --dir ${PROJECT}`);
});

test("a check that hangs is stopped and said once, without trapping the editor", async () => {
  const command = fakeContexer("setTimeout(() => {}, 60000);");
  const client = fakeClient();
  const hooks = await ContexerPlugin({ client, directory: PROJECT }, { command, timeoutMs: 300 });

  const began = Date.now();
  await hooks.event(idle("ses_1"));

  assert.ok(Date.now() - began < 10000);
  assert.equal(client.sent.length, 1);
  assert.equal(client.sent[0].body.noReply, true);
  assert.match(client.sent[0].body.parts[0].text, /did not finish/);
});

test("when contexer is not on PATH the person is told once", async () => {
  const client = fakeClient();
  const hooks = await ContexerPlugin({ client, directory: PROJECT }, { command: ["contexer-not-installed-anywhere"] });

  await hooks.event(idle("ses_1"));
  await hooks.event(idle("ses_1"));

  assert.equal(client.sent.length, 1);
  assert.equal(client.sent[0].body.noReply, true);
  assert.match(client.sent[0].body.parts[0].text, /PATH/);
});
