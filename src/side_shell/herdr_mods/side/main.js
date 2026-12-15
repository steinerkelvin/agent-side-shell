// Opens a `side` shell beside a terminal: a watched zsh in a pane to its right, whose
// failed commands reach the agent in that terminal (`side` is the agent-side-shell tool).
//
// Draws nothing. `mod.open` shows it as a 2px dialog that runs `side` and closes itself:
//   keys.json   "ctrl-shift-s": "mod.open:side"       acts on the focused terminal
//   a button    openOverlay({ mod: "side", kind: "dialog", width: 2, height: 2,
//                             props: { terminal, cwd } })   acts on that terminal
// `side` reads the terminal it belongs to from HC_TERMINAL_ID, which a mod's `exec` does not
// have, so it is passed through `env`. Local terminals only.
//
// From a side shell itself it goes back to the agent's terminal instead of nesting a second
// shell, so the same key moves both ways.
import { View, div } from "gpui-kit";
import { checking, closeOverlay, exec, focused, hc, home, notify, props, run } from "herdr";

// Local addresses are bare ("t7s"); another machine's carry a "<machine>/" prefix.
export function sideTarget(p, f) {
  // A pane may show another terminal in place of its own (`terminal.show`): that one is meant.
  const terminal = p?.terminal ?? f?.shown ?? f?.terminal ?? null;
  if (!terminal) return { error: "Focus a terminal first." };
  if (terminal.includes("/")) return { error: "The side shell only works on this machine." };
  return { terminal, cwd: p?.cwd ?? f?.cwd ?? null };
}

// `side` names its shells "side-<agent terminal>" and "side-<agent terminal>-<N>", each that
// terminal's child.
export function sideParent(info) {
  return info?.name?.startsWith("side-") && info.parent ? info.parent : null;
}

async function openSide(target) {
  try {
    const got = await hc(["get", target.terminal, "--json"]);
    const parent = got.code === 0 ? sideParent(JSON.parse(got.stdout)) : null;
    if (parent) return run("pane.focus", { terminal: parent });
    const r = await exec("env", [`HC_TERMINAL_ID=${target.terminal}`, "side"], { cwd: target.cwd ?? home() });
    if (r.code !== 0) notify({ title: "Side shell", body: r.stderr.trim() || `side exited ${r.code}`, level: "error" });
  } catch (error) {
    notify({ title: "Side shell", body: String(error), level: "error" });
  }
}

export default class Side extends View {
  init() {
    const p = props() ?? {};
    if (!p.overlay || checking()) return;
    const target = sideTarget(p, focused());
    if (target.error) {
      notify({ title: "Side shell", body: target.error, level: "warning" });
      closeOverlay(p.overlay);
      return;
    }
    // The dialog stays up until `side` returns: closing it ends this copy and its pending work.
    openSide(target).finally(() => closeOverlay(p.overlay));
  }

  render() {
    return div();
  }
}
