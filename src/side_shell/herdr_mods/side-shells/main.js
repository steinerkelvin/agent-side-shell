// The side shells of the focused agent terminal (or of the agent a focused side shell
// belongs to), as a dialog: each shell's state, folder, the command running or the last
// one, and how much finished output its agent has not read yet (`side output --unread`).
// Under the list, the end of the selected shell's screen; `o` swaps it for what the
// shell's last finished command printed, from its recording (`side output --peek`,
// which leaves it unread for the agent), and back.
//
// ↑/↓, j/k or Ctrl+N/Ctrl+P pick · Enter or a click goes to it · p peeks at it live
// · c presses Ctrl+C in it · o output or screen · n opens another · Esc closes.
// Refreshes every second while open.
//
// Data comes from `side ls --json` (the agent-side-shell tool), which
// takes the agent's terminal from SIDE_OWNER. `exec` has no environment option, so it
// goes through `env`, as the `side` mod does. Local terminals only.
import { View, div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { closeOverlay, exec, focused, hc, home, notify, props, run, settings, terminals, theme } from "herdr";

const PREVIEW_LINES = 14;
const REFRESH_MS = 1000;
const DIGITS = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨"];
// Keystrokes that move the selection, and which way.
const STEPS = { down: 1, j: 1, "ctrl-n": 1, up: -1, k: -1, "ctrl-p": -1 };

// The agent whose side shells to list: the focused terminal, or its parent when the
// focused terminal is itself a side shell ("side-<agent>" / "side-<agent>-<N>").
export function owner(f, all) {
  const address = f?.terminal ?? null;
  if (!address) return { error: "Focus a terminal first." };
  if (address.includes("/")) return { error: "Side shells only work on this machine." };
  const t = all.find((x) => x.address === address);
  if (t?.name?.startsWith("side-") && t.parent) return { terminal: t.parent };
  return { terminal: address };
}

export function tilde(path, homeDir) {
  if (!path) return "?";
  return homeDir && (path === homeDir || path.startsWith(homeDir + "/")) ? "~" + path.slice(homeDir.length) : path;
}

export function doing(s) {
  if (s.running) return { text: `${s.running.cmd}`, note: `${s.running.seconds}s`, kind: "working" };
  if (s.last) {
    const failed = s.last.exit !== 0 && s.last.exit !== 130 && s.last.exit !== 141;
    return { text: s.last.cmd, note: `exit ${s.last.exit} · ${s.last.dur}s`, kind: failed ? "blocked" : "idle" };
  }
  return { text: "", note: "", kind: "idle" };
}

// What the lower pane shows: the end of the screen, or of a command's output under the
// two lines `side output` heads it with (exit code and folder, then the command line).
export function paneLines(isOutput, text) {
  const all = text.replace(/\n+$/, "").split("\n");
  if (!isOutput || all.length <= PREVIEW_LINES) return all.slice(-PREVIEW_LINES);
  return [...all.slice(0, 2), ...all.slice(2 - PREVIEW_LINES)];
}

export default class SideShells extends View {
  init(_props, cx) {
    this.handle = cx.focus_handle();
    this.handle.focus();
    cx.timer.after(300, () => this.handle.focus());
    const target = owner(focused(), terminals());
    this.error = target.error ?? null;
    this.terminal = target.terminal ?? null;
    this.shells = null;
    this.at = 0;
    this.preview = "";
    // The lower pane: the shell's screen, or its last command's output.
    this.showOutput = false;
    this.output = "";
    // Which command `output` belongs to; undefined until it has been read once.
    this.outputOf = undefined;
    if (!this.terminal) return;
    this.agentName = terminals().find((x) => x.address === this.terminal)?.name ?? null;
    cx.spawn(async (cx) => {
      await this.refresh();
      cx.notify();
    });
    cx.timer.every(REFRESH_MS, (cx) => {
      cx.spawn(async (cx) => {
        await this.refresh();
        cx.notify();
      });
    });
  }

  side(args) {
    return exec("env", [`SIDE_OWNER=${this.terminal}`, "side", ...args], { cwd: home() });
  }

  async refresh() {
    if (this.busy) return;
    this.busy = true;
    try {
      const r = await this.side(["ls", "--json"]);
      if (r.code !== 0) throw new Error(r.stderr.trim() || `side ls exited ${r.code}`);
      this.shells = JSON.parse(r.stdout).shells ?? [];
      this.error = null;
      this.at = Math.min(this.at, Math.max(0, this.shells.length - 1));
      const sel = this.shells[this.at];
      if (this.showOutput) await this.readOutput(sel);
      else if (sel?.state === "live") {
        const read = await hc(["read", sel.name]);
        this.preview = read.code === 0 ? read.stdout : "";
      } else this.preview = "";
    } catch (error) {
      this.error = String(error?.message ?? error);
    } finally {
      this.busy = false;
    }
  }

  // Read once per command: a recording does not change after its command has ended.
  // Only a read that worked is kept, so a failed one is tried again at the next refresh.
  async readOutput(sel) {
    const of = sel?.last ? `${sel.shell}:${sel.last.since}:${sel.last.dur}` : null;
    if (of === this.outputOf) return;
    // Not the previous selection's output while this one is fetched, or if it fails.
    this.output = "";
    this.outputOf = undefined;
    if (!of) {
      this.output = "No command has finished in this shell yet.";
      this.outputOf = of;
      return;
    }
    const r = await this.side(["output", "--shell", String(sel.shell), "--last", "1", "--peek"]);
    // The selection moved while this was read: the next refresh reads the new one.
    if (this.selected()?.shell !== sel.shell) return;
    if (r.code !== 0) {
      this.output = r.stderr.trim() || `side output exited ${r.code}`;
      return;
    }
    this.output = r.stdout;
    this.outputOf = of;
  }

  close() {
    closeOverlay(props()?.overlay);
  }

  selected() {
    return this.shells?.[this.at] ?? null;
  }

  // A live shell gets the focus; a gone one is opened again under the same number.
  go(s) {
    if (!s) return;
    this.close();
    this.side([String(s.shell)]).then((r) => {
      if (r.code !== 0) notify({ title: "Side shell", body: r.stderr.trim() || `side exited ${r.code}`, level: "error" });
    });
  }

  act(key, cx) {
    const s = this.selected();
    if (key === "p" && s?.state === "live" && s.address) {
      this.close();
      run("terminal.peek", { terminal: s.address });
    } else if (key === "c" && s?.state === "live") {
      // `cx` lives only for this key press: the spawned task gets its own.
      cx.spawn(async (cx) => {
        await hc(["keys", s.name, "ctrl+c"]);
        await this.refresh();
        cx.notify();
      });
    } else if (key === "o") {
      this.showOutput = !this.showOutput;
      this.outputOf = undefined;
      cx.spawn(async (cx) => {
        await this.refresh();
        cx.notify();
      });
    } else if (key === "n") {
      this.close();
      this.side(["new"]);
    } else return false;
    return true;
  }

  hint(t, label) {
    return div().px(6).py(1).rounded(4).bg(t.raised).text_color(t.dim).child(label);
  }

  row(t, s, i) {
    const on = i === this.at;
    const d = doing(s);
    const gone = s.state !== "live";
    return h_flex()
      .id(`side-${s.shell}`)
      .px(10)
      .h(32)
      .gap(10)
      .items_center()
      .rounded(7)
      .cursor_pointer()
      .when(on, (el) => el.bg(t.hover))
      .hover((st) => st.bg(t.hover))
      .on_click(() => this.go(s))
      .child(div().w(16).flex_none().text_color(gone ? t.dim : t[d.kind] ?? t.foreground).child(DIGITS[s.shell - 1] ?? String(s.shell)))
      .child(div().w(150).flex_none().truncate().text_color(gone ? t.dim : t.muted).child(tilde(s.cwd, home())))
      .child(div().flex_1().truncate().text_color(gone ? t.dim : t.foreground).child(gone ? "closed" : d.text || "idle"))
      .when(Boolean(d.note) && !gone, (el) => el.child(div().flex_none().text_size(11).text_color(t[d.kind] ?? t.dim).child(d.note)))
      .when(s.unread > 0, (el) =>
        el.child(div().flex_none().px(6).rounded(8).bg(t.accent).text_color(t.accent_foreground).text_size(11).child(`${s.unread} unread`)),
      );
  }

  render() {
    const t = theme();
    const shells = this.shells ?? [];
    const lines = paneLines(this.showOutput, this.showOutput ? this.output : this.preview);
    const body = this.error
      ? div().p(12).text_color(t.blocked).child(this.error)
      : this.shells === null
        ? div().p(12).text_color(t.dim).child("Loading…")
        : !shells.length
          ? div().p(12).text_color(t.dim).child("No side shells for this agent yet. Press n to open one.")
          : v_flex().gap(2).children(shells.map((s, i) => this.row(t, s, i)));
    return v_flex()
      .id("side-shells")
      .track_focus(this.handle)
      .size_full()
      .p(16)
      .gap(10)
      .bg(t.popover)
      .text_size(13)
      .on_key_down((e, cx) => {
        // The whole chord, so Ctrl+N moves down and only a plain `n` opens a shell.
        const k = e.keystroke;
        const n = shells.length;
        const step = STEPS[k];
        if (k === "escape") return this.close();
        if (step && n) this.at = (this.at + n + step) % n;
        else if (k === "enter") return this.go(this.selected());
        else if (step || !this.act(k, cx)) return;
        cx.stop_propagation();
        if (step) cx.spawn(async (cx) => (await this.refresh(), cx.notify()));
        cx.notify();
      })
      .child(
        h_flex()
          .items_center()
          .gap(8)
          .child(div().flex_none().text_size(15).font_semibold().text_color(t.foreground).child("Side shells"))
          .child(div().flex_1().truncate().text_color(t.dim).child(this.agentName ?? this.terminal ?? ""))
          .child(this.hint(t, "↵ go"))
          .child(this.hint(t, "p peek"))
          .child(this.hint(t, "c ctrl+c"))
          .child(this.hint(t, this.showOutput ? "o screen" : "o output"))
          .child(this.hint(t, "n new"))
          .child(this.hint(t, "Esc")),
      )
      .child(body)
      .when(lines.some((l) => l.trim()), (el) =>
        el.child(
          v_flex()
            .flex_1()
            .min_h(0)
            .overflow_hidden()
            .p(8)
            .rounded(7)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .font_family(settings().font_family ?? "JetBrains Mono")
            .text_size(11.5)
            .text_color(t.muted)
            .children(lines.map((l, i) => div().id(`pv-${i}`).whitespace_nowrap().overflow_hidden().child(l || " "))),
        ),
      );
  }
}
