import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { Held } from '../types'

// Held tells, for Claude Code running in a Herdr terminal. `side tell` and the side
// shell's failure notes reach the agent through `hc send`, and hc holds a send while
// it thinks this terminal's input box has a draft (a deleted draft still counts until
// the next submit). Each held send is a live `hc send <this terminal> <text>` process;
// this band above the prompt lists them, so a hold is not silent.
//
// Outside Herdr (no HC_TERMINAL_ID) it adds no hook beyond the one that finds that out:
// no timer, no process, no drawing.

const held = atom({ plugin: 'side-shell', key: 'held' } as const, [] as Held[])

const POLL_MS = 3000
// `side tell` itself waits this long before leaving hc to deliver alone.
const GRACE_SECONDS = 3

export function parseHeld(ps: string, terminal: string): Held[] {
  const found: Held[] = []
  for (const line of ps.split('\n')) {
    const m = line.match(/^\s*(\d+)\s+(?:\S*\/)?hc send (\S+) (.*)$/)
    if (!m || m[2] !== terminal) continue
    const seconds = Number(m[1])
    if (seconds < GRACE_SECONDS) continue
    found.push({ seconds, text: label(m[3] ?? '') })
  }
  return found.sort((a, b) => b.seconds - a.seconds)
}

// What the message is, in a few words. ps shows a line break in an argument as a
// space, so a command ends where `tell` adds its output or its pointer to it.
// A command's result reads as its command; words read as themselves, quoted.
export function label(text: string): string {
  const firstLine = (s: string) =>
    (s.split(/\s(?:--- its output ---|What it printed:|Note:)/)[0] ?? '').trim()
  const cmd = text.match(/\bcmd=(.*)$/)
  if (cmd) {
    const command = firstLine(cmd[1] ?? '').replace(/\s*(&&|;)\s*tell\b.*$/, '')
    return text.startsWith('Failed in') ? `${command} (failed)` : command
  }
  const said = text.match(/with `tell`: (.*)$/)
  return `"${firstLine(said?.[1] ?? text)}"`
}

function short(text: string, max = 30): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`
}

function age(seconds: number): string {
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m`
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const result = await next(e)
    const terminal = (await $.env.get('HC_TERMINAL_ID'))?.trim()
    if (!terminal) return result

    let last = '[]'
    $.clock.every(POLL_MS, async () => {
      const ps = await $.process.run(['ps', '-ww', '-eo', 'etimes=,args='])
      if (ps.exitCode !== 0) return
      const now = parseHeld(ps.stdout, terminal)
      const key = JSON.stringify(now)
      if (key === last) return
      last = key
      await update($, held, () => now)
    })

    on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
      const list = await read($, held)
      const oldest = list[0]
      if (!oldest || e.props.hasSurvey) return next(e)

      const { Box, Text } = $.ui.resolve(e)
      const names = list.map(one => short(one.text)).join(' · ')
      const noun = list.length === 1 ? 'tell' : 'tells'

      return (
        <Box>
          <Text color="yellow">⏳ </Text>
          <Text>
            {list.length} {noun} held {age(oldest.seconds)}:{' '}
          </Text>
          <Text dimColor>{names} — sent on your next submit</Text>
        </Box>
      )
    })
    return result
  })
}
