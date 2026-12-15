import { expect, mock, test } from 'claude-code/testing'

import { label, parseHeld } from './held-tells'

const PS = [
  '   15 hc send t154 Said from the side shell with `tell`: di',
  '   11 /usr/local/bin/hc send t154 Said from the side shell with `tell`: do',
  '   15 sh -c err=$("$@" 2>&1 >/dev/null) sh hc send t154 Said from the side shell with `tell`: di',
  '    1 hc send t154 Said from the side shell with `tell`: fresh',
  '  600 hc send t150 Said from the side shell with `tell`: other terminal',
  '   40 hc send t154 plain text from somewhere else',
].join('\n')

test('lists only held sends to this terminal, past the grace, oldest first', async () => {
  expect(parseHeld(PS, 't154')).toEqual([
    { seconds: 40, text: '"plain text from somewhere else"' },
    { seconds: 15, text: '"di"' },
    { seconds: 11, text: '"do"' },
  ])
  expect(parseHeld(PS, 't999')).toEqual([])
})

test('a command result reads as its command, words as quoted words', async () => {
  expect(
    label(
      'Sent from the side shell with `tell`: exit=0 dur=0.0s cwd=/srv/app cmd=zfs list -d0 && tell --- its output --- NAME USED',
    ),
  ).toBe('zfs list -d0')
  expect(
    label(
      'Failed in the side shell: exit=1 dur=0.0s cwd=/w cmd=rm ~/.config/x What it printed: `side output`.',
    ),
  ).toBe('rm ~/.config/x (failed)')
  expect(label('Said from the side shell with `tell`: two words')).toBe('"two words"')
})

test('outside Herdr it starts no timer and runs nothing', async ($, on) => {
  mock.env(on, {})
  let polls = 0
  let runs = 0
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => {
    polls++
    return { value: undefined }
  })
  on('process.run', () => {
    runs++
    return { deny: 'not expected outside Herdr' }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  expect(polls).toBe(0)
  expect(runs).toBe(0)
})
