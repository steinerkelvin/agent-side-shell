// One held `hc send`: when it started (ps etimes, seconds ago) and its text.
export type Held = { seconds: number; text: string }

declare module 'claude-code' {
  interface PluginState {
    'side-shell': { held: Held[] }
  }
}
