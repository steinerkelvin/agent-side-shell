// Runs `side fork` for a terminal: a second Claude session that starts as a copy of the
// agent's own, in a pane to its right (`side` is the agent-side-shell tool).
//
// Draws nothing. `mod.open` shows it as a 2px dialog that runs `side fork` and closes itself:
//   keys.json   "ctrl-alt-f": "mod.open:side-fork"    acts on the focused terminal
//   a button    openOverlay({ mod: "side-fork", kind: "dialog", width: 2, height: 2,
//                             props: { terminal, cwd } })   acts on that terminal
// `side` reads the terminal it belongs to from HC_TERMINAL_ID, which a mod's `exec` does not
// have, so it is passed through `env`. Local terminals only.
//
// From a side shell it forks the agent that shell belongs to, as `side fork` typed there does.
import { View, div } from "gpui-kit";
import { checking, closeOverlay, exec, focused, hc, home, notify, props } from "herdr";

// Local addresses are bare ("t7s"); another machine's carry a "<machine>/" prefix.
export function forkTarget(p, f) {
  // A pane may show another terminal in place of its own (`terminal.show`): that one is meant.
  const terminal = p?.terminal ?? f?.shown ?? f?.terminal ?? null;
  if (!terminal) return { error: "Focus a terminal first." };
  if (terminal.includes("/")) return { error: "A fork only works on this machine." };
  return { terminal, cwd: p?.cwd ?? f?.cwd ?? null };
}

// `side` names its shells "side-<agent terminal>" and "side-<agent terminal>-<N>", each that
// terminal's child.
export function sideParent(info) {
  return info?.name?.startsWith("side-") && info.parent ? info.parent : null;
}

async function fork(target) {
  try {
    const got = await hc(["get", target.terminal, "--json"]);
    const parent = got.code === 0 ? sideParent(JSON.parse(got.stdout)) : null;
    const agent = parent ?? target.terminal;
    const r = await exec("env", [`HC_TERMINAL_ID=${agent}`, "side", "fork"], { cwd: target.cwd ?? home() });
    if (r.code !== 0) notify({ title: "Fork", body: r.stderr.trim() || `side fork exited ${r.code}`, level: "error" });
  } catch (error) {
    notify({ title: "Fork", body: String(error), level: "error" });
  }
}

export default class SideFork extends View {
  init() {
    const p = props() ?? {};
    if (!p.overlay || checking()) return;
    const target = forkTarget(p, focused());
    if (target.error) {
      notify({ title: "Fork", body: target.error, level: "warning" });
      closeOverlay(p.overlay);
      return;
    }
    // The dialog stays up until `side fork` returns: closing it ends this copy and its pending work.
    fork(target).finally(() => closeOverlay(p.overlay));
  }

  render() {
    return div();
  }
}
