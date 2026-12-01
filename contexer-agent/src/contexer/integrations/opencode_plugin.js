// contexer: OpenCode plugin written by `contexer init --agent opencode`
//
// What it does: when an OpenCode session goes idle (the agent has finished its turn), it runs
// `contexer hook stop --agent opencode` in this project. That command replays the acceptance checks a
// person approved, in a real browser, and answers in JSON. When a check fails, this plugin sends what the
// browser saw into the same session as the next prompt, so the agent repairs it in the chat you are in.
// After three failures in a row Contexer gives up, and the plugin shows that the work is NOT proven,
// without starting the model. When the checks pass, or there is no approved check, it sends nothing.
// It leaves alone a sub-agent's session and a turn you stopped yourself.
// Every decision is Contexer's (in Python); this file only carries it. It runs only a local command and
// sends text only into your own OpenCode session.
//
// It needs `contexer` on your PATH. To remove it: delete this file. Contexer will not overwrite a file
// here that it did not write; this first line is how it tells.

import { spawn } from "node:child_process";

// A replay starts the app and a browser; Contexer's own limit for one is 600 s. A little more, then stop it.
const TIMEOUT_MS = 11 * 60 * 1000;

export const ContexerPlugin = async ({ client, directory }, options = {}) => {
  const run = options.run ?? runCommand;
  const command = options.command ?? ["contexer"];
  const timeoutMs = options.timeoutMs ?? TIMEOUT_MS;
  const checking = new Set(); // sessions with a check running: never two at once for one session
  const stopped = new Set(); // sessions whose turn the person aborted
  let saidMissing = false;

  const say = (id, text, noReply) =>
    client.session.promptAsync({ path: { id }, body: { noReply, parts: [{ type: "text", text }] } });

  async function isSubAgent(id) {
    try {
      const found = await client.session.get({ path: { id } });
      return Boolean(found?.data?.parentID); // a task's session; the person's own session has no parent
    } catch {
      return false;
    }
  }

  async function check(id) {
    if (await isSubAgent(id)) return;
    const args = [...command.slice(1), "hook", "stop", "--agent", "opencode", "--dir", directory];
    const input = JSON.stringify({ session_id: id, cwd: directory, hook_event_name: "session.idle" });
    const result = await run({ file: command[0], args, cwd: directory, input, timeoutMs });
    if (result.missing) {
      if (!saidMissing) {
        saidMissing = true;
        await say(id, "Contexer's plugin could not start `contexer`: it is not on the PATH OpenCode runs with, so nothing was checked. Install Contexer there, then restart OpenCode.", true);
      }
      return;
    }
    if (result.timedOut) {
      await say(id, `Contexer's check did not finish in ${Math.round(timeoutMs / 1000)} s and was stopped, so nothing was decided.`, true);
      return;
    }
    const answer = JSON.parse(result.stdout.trim().split("\n").pop() || "{}");
    if (!answer.message) return; // passed, nothing changed, or no approved check
    await say(id, answer.message, !answer.refuse); // refused: the agent's next prompt; otherwise shown only
  }

  return {
    event: async ({ event } = {}) => {
      try {
        const id = event?.properties?.sessionID;
        if (event?.type === "session.error" && event.properties?.error?.name === "MessageAbortedError") {
          stopped.add(id); // the person pressed stop: do not start the agent again on this idle
          return;
        }
        if (event?.type !== "session.idle") return;
        if (stopped.delete(id)) return;
        if (!id || checking.has(id)) return;
        checking.add(id);
        try {
          await check(id);
        } finally {
          checking.delete(id);
        }
      } catch {
        // Never throw into OpenCode: a plugin that breaks must not break the editor.
      }
    },
  };
};

// Run one command with `input` on stdin; resolve with what it printed. Never rejects.
function runCommand({ file, args, cwd, input, timeoutMs }) {
  return new Promise((resolve) => {
    let stdout = "";
    let done = false;
    let timer;
    const finish = (result) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      resolve({ stdout, ...result });
    };
    let child;
    try {
      child = spawn(file, args, { cwd, windowsHide: true, detached: process.platform !== "win32" });
    } catch (error) {
      return finish({ missing: error?.code === "ENOENT", failed: true });
    }
    timer = setTimeout(() => {
      stopTree(child);
      finish({ timedOut: true });
    }, timeoutMs);
    child.on("error", (error) => finish({ missing: error?.code === "ENOENT", failed: true }));
    child.stdout.on("data", (chunk) => (stdout += chunk));
    child.on("close", () => finish({}));
    child.stdin.on("error", () => {});
    child.stdin.end(input);
  });
}

// The replay starts an app and a browser under `contexer`: stop all of them, not only the first.
function stopTree(child) {
  try {
    if (process.platform === "win32") {
      spawn("taskkill", ["/pid", String(child.pid), "/T", "/F"], { windowsHide: true }).on("error", () => {});
    } else {
      process.kill(-child.pid, "SIGKILL");
    }
  } catch {
    try {
      child.kill("SIGKILL");
    } catch {}
  }
}
