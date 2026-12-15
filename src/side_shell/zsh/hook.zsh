# Reports each command as OSC 7501. hc types no notes about this shell: a failed
# command reaches the parent agent through `side note --failed`, and quiet commands
# are spooled to $SIDE_SPOOL for `side digest`. On exit, `side note --closed` sends
# the quiet ones the digest has not shown yet; with none, the shell closes quietly. The
# command in progress is in `.running` and the last result in `.last`, which is
# what `side wait` reads. Every command is also appended to `log.jsonl` with the line
# counts that bound its output, for `side output`. A command starting with a space
# leaves no trace.
#
# Each command's output also sits between two command marks (OSC 133 `C` and `D`).
# `side` runs this shell under a recorder that saves what is between them
# (side_shell/recorder.py). `side=<id>` names the command; `rec=` carries the word
# the recorder gave this shell, which tells its marks from any other program's.
zmodload zsh/datetime zsh/zselect

# These exit 1 as an ordinary answer, not a failure.
typeset -ga _side_rows=()
typeset -ga _side_exit1_ok=(grep rg ag diff cmp test '[' '[[')

# `side` names the jq it found, as the shell's own PATH may have none.
typeset -g _side_jq=${SIDE_JQ:-jq}
unset SIDE_JQ
# And how to run that same `side` (a command line, quoted as for a shell): the Host
# started this shell with its own PATH, which may not have it. A shell opened by a
# `side` that did not say uses the one on PATH.
if [[ -n ${SIDE_BIN-} ]]; then
  typeset -ga _side_bin=("${(@Q)${(z)SIDE_BIN}}")
else
  typeset -ga _side_bin=(command side)
fi
unset SIDE_BIN

_side_report() { printf '\e]7501;%s\e\\' "$1" > /dev/tty }
# Kept out of the environment, like the owner below: programs run here don't get it.
typeset -g _side_rec=${SIDE_RECORD-}
unset SIDE_RECORD
_side_mark() { printf '\e]133;%s%s\e\\' "$1" "${_side_rec:+;rec=$_side_rec}" > /dev/tty }

# True when exit 1 came from one of those commands: the last stage of a single
# pipeline. Anything compound is ambiguous, so it counts as a failure.
_side_exit1_is_answer() {
  local -a words=(${(z)1})
  local word i=0 stage=1
  for word in $words; do
    (( ++i ))
    case $word in
      ';'|';;'|'&'|'&&'|'&|'|'&!'|'||'|'('|')'|'{'|'}') return 1 ;;
      '|'|'|&') stage=$(( i + 1 )) ;;
    esac
  done
  (( ${_side_exit1_ok[(Ie)${words[stage]}]} ))
}

# Each record appears whole under its final name, so a reader never sees a partial one.
_side_write() {
  [[ -n ${SIDE_SPOOL-} ]] || return 0
  local name=$1 tmp="$SIDE_SPOOL/.$$.tmp"
  shift
  command $_side_jq -cn --arg cwd "$PWD" "$@" '$ARGS.named' >| "$tmp" \
    && command mv -f "$tmp" "$SIDE_SPOOL/$name"
}

# A command as one line, in $REPLY, for the records and the notes. A line break shows as
# ⏎: with a space in its place, a paste of several lines reads as one command, and a
# reader takes the second line for arguments of the first. Other control characters
# become a space.
_side_flat() {
  setopt localoptions extendedglob
  REPLY=${1//[[:space:]]#$'\n'[[:space:]]#/ ⏎ }
  REPLY=${${REPLY%% ⏎ }//[[:cntrl:]]/ }
}

_side_not_running() { [[ -n ${SIDE_SPOOL-} ]] && command rm -f "$SIDE_SPOOL/.running" }

# This terminal's screen and all its history, printed by the host that runs it; fails
# when the host can't say. `side` names the host in $SIDE_HOST (Herdr when unset), and
# _side_read calls _side_screen_<host>: another host adds its function here.
_side_screen_herdr() {
  [[ -n ${HC_TERMINAL_ID-} ]] || return 1
  command hc read "$HC_TERMINAL_ID" --lines 1000000 2>/dev/null
}

# tmux: the pane's own screen and all its history, as it is on screen (rows are not
# joined). The rows below the cursor are blank; $(...) in _side_read drops them, so the
# last row is the one the cursor is on, as with hc. Matches `TmuxHost.read`.
_side_screen_tmux() {
  [[ -n ${TMUX_PANE-} ]] || return 1
  command tmux capture-pane -p -S - -t "$TMUX_PANE" 2>/dev/null
}

# This terminal's screen and history as lines, in $_side_rows; empty when hc can't say.
# `side output` cuts a command's output out of `hc read` by line numbers taken here. hc
# reads the pty on its own, so it is asked until two answers agree and the last line
# ends as $1 does, if given: by then it has drawn everything written before this hook.
_side_read() {
  _side_rows=()
  local screen=_side_screen_${_side_host:-${SIDE_HOST:-herdr}}
  [[ -n ${SIDE_SPOOL-} ]] && (( ${+functions[$screen]} )) || return 0
  local text prev= i
  for i in {1..10}; do
    text=$($screen) || return 0
    if [[ $text == "$prev" ]]; then
      # Quoted, so blank lines count: `side output` splits the same text the same way.
      _side_rows=("${(@f)text}")
      # Once old lines are gone, hc says so in a line of its own after the screen. Any
      # other reason means these lines aren't the history `side output` will read.
      if [[ ${_side_rows[-1]} == '[hc] incomplete:'* ]]; then
        [[ ${_side_rows[-1]} == '[hc] incomplete: older output'* ]] || { _side_rows=(); return 0 }
        shift -p _side_rows
      fi
      local last=${_side_rows[-1]}
      [[ -z ${1-} || $last == *"$1" || ( -n $last && $1 == *"$last" ) ]] && return 0
      _side_rows=()
      zselect -t 1
    fi
    prev=$text
  done
}

# The command's output starts under the line it was typed on: its number and its text,
# the anchor. The history keeps a bounded number of lines, so a long output pushes old
# ones off the top and every line moves up; the anchor finds where it went.
_side_preexec() {
  _side_cmd=$1 _side_t0=$EPOCHREALTIME _side_start= _side_anchor=
  if [[ $1 != ' '* ]]; then
    # A command wider than the screen wraps; its last row then holds only its end.
    local -a typed=("${(@f)1}")
    _side_read "${typed[-1]%%[[:space:]]#}"
    if (( ${#_side_rows} )); then
      _side_start=${#_side_rows} _side_anchor=${_side_rows[-1]}
    fi
    _side_flat "$1"
    _side_write .running --argjson since "$_side_t0" --arg cmd "${REPLY[1,300]}" 2>/dev/null
  fi
  _side_report 'state=working:app=side-shell'
  # Last, so that nothing this hook prints lands in the command's output.
  [[ $1 != ' '* ]] && _side_mark "C;side=$_side_t0"
}

# Where the anchor line is now, in $REPLY: at or above its old number (1-based), or empty.
_side_find_anchor() {
  REPLY=
  local i
  for (( i = $1; i >= 1; i-- )); do
    [[ ${_side_rows[i]} == "$_side_anchor" ]] && { REPLY=$i; return 0 }
  done
}

# Every command, failed or not, for `side output`. One short line is one append.
_side_log() {
  [[ -n ${SIDE_SPOOL-} ]] || return 0
  command $_side_jq -cn --arg cwd "$PWD" "$@" '$ARGS.named' >> "$SIDE_SPOOL/log.jsonl"
}

# A `tell` message that hc held back is delivered after `side tell` has returned. If
# that failed, why is in a file here: say it once, at the next prompt.
_side_tell_failures() {
  [[ -n ${SIDE_SPOOL-} ]] || return 0
  local file
  local -a rows
  for file in "$SIDE_SPOOL"/tell-failed.*(N); do
    rows=("${(@f)$(<$file)}")
    print -r -- "side: not sent to the agent: ${rows[1]}"
    (( ${#rows} > 1 )) && print -rl -- "${(@)rows[2,-1]}"
    command rm -f "$file"
  done
}

_side_precmd() {
  local rc=$?
  _side_tell_failures
  [[ -n ${_side_cmd-} ]] || return 0
  _side_flat "$_side_cmd"
  local raw=$_side_cmd cmd=$REPLY state=done
  _side_cmd=
  # Same test as preexec, on the raw text: a leading tab is not a leading space.
  if [[ $raw == ' '* ]]; then
    _side_tell= _side_note= _side_edit= _side_now=
    _side_not_running
    _side_report 'state=idle:app=side-shell'
    return 0
  fi
  _side_mark "D;$rc;side=$_side_t0"
  # `tell` alone is not a command to report: it sends the one logged before it.
  if [[ $_side_tell == (previous|help) ]]; then
    local asked=$_side_tell push=$_side_now
    _side_tell= _side_now=
    _side_not_running
    _side_report 'state=idle:app=side-shell'
    [[ $asked == help ]] && return 0
    _side_edit_note || return 0
    if [[ -n $_side_note ]]; then
      # One word with its option, so that words starting with a dash stay words.
      side tell --shell ${SIDE_SLOT:-1} ${push:+--push} "--only-note=$_side_note"
    else
      side tell --shell ${SIDE_SLOT:-1} ${push:+--push}
    fi
    return 0
  fi
  # 130 is Ctrl-C; 141 is SIGPIPE, as when a pager is quit before the end.
  if (( rc != 0 && rc != 130 && rc != 141 )) && ! { (( rc == 1 )) && _side_exit1_is_answer "$raw" }; then
    state=error
  fi
  local dur=$(printf %.1f $(( EPOCHREALTIME - _side_t0 )))
  local -a result=(--argjson exit "$rc" --argjson dur "$dur" --arg cmd "$cmd")
  [[ $state == done ]] && _side_write "$EPOCHREALTIME.json" "${result[@]}" 2>/dev/null
  local -a lines=()
  if [[ -n $_side_start ]]; then
    _side_read
    if (( ${#_side_rows} )); then
      _side_find_anchor $(( _side_start < ${#_side_rows} ? _side_start : ${#_side_rows} ))
      # Gone off the top: the output itself filled the history, so all of it is output.
      lines=(--argjson start "${REPLY:-0}" --argjson end "${#_side_rows}"
        --arg anchor "$_side_anchor")
      [[ -n $REPLY ]] || lines+=(--argjson cut true)
    fi
  fi
  _side_rows=()
  _side_log --argjson since "$_side_t0" --arg id "$_side_t0" "${result[@]}" "${lines[@]}" \
    2>/dev/null
  # `.last` lands before `.running` goes, so a waiter always finds the result.
  _side_write .last --argjson since "$_side_t0" --arg id "$_side_t0" "${result[@]}" 2>/dev/null
  _side_not_running
  # A second or later shell says which it is; the first reads as it always has.
  local tag=
  (( ${SIDE_SLOT:-1} > 1 )) && tag="shell=$SIDE_SLOT "
  local line="${tag}exit=$rc dur=${dur}s cwd=$PWD cmd=${cmd[1,300]}"
  _side_report "state=${state}:app=side-shell:msg=$(print -rn -- "$line" | command base64 -w0)"
  # A line that ends in `tell` sends this result with its output: no failure note too.
  # Otherwise the note goes, and `.noted` keeps its id, so that a `tell` on the next
  # line sends only the output the note left out.
  if [[ $state == error && -z $_side_tell ]]; then
    _side_write .noted --arg id "$_side_t0" 2>/dev/null
    side note --shell ${SIDE_SLOT:-1} --failed "${line#$tag}"
  fi
  if [[ -n $_side_tell ]]; then
    local push=$_side_now
    _side_tell= _side_now=
    # A `tell -e` left empty sends nothing: a failure still gets its note.
    if ! _side_edit_note; then
      if [[ $state == error ]]; then
        _side_write .noted --arg id "$_side_t0" 2>/dev/null
        side note --shell ${SIDE_SLOT:-1} --failed "${line#$tag}"
      fi
      return 0
    fi
    side tell --shell ${SIDE_SLOT:-1} ${push:+--push} ${_side_note:+"--note=$_side_note"}
  fi
}

# For `tell -e`: open the editor on a draft holding the words so far, and make what
# it holds on quitting the words. Fails when there is nothing to send. It runs here in
# precmd, after the command's end mark, so the editor's screen is not recorded as the
# command's output.
_side_edit_note() {
  [[ -n $_side_edit ]] || return 0
  _side_edit=
  local dir=${SIDE_SPOOL:-${TMPDIR:-/tmp}}
  local draft
  draft=$(command mktemp --suffix=.md "$dir/tell-draft.XXXXXX") || return 1
  [[ -n $_side_note ]] && print -r -- "$_side_note" > $draft
  # Split like a command line, so `VISUAL='nvim -c "set spell"'` keeps its quoting.
  local -a editor=(${(Q)${(z)${VISUAL:-${EDITOR:-vi}}}})
  if ! $editor $draft; then
    print -r -- "tell: nothing sent; the draft is in $draft"
    return 1
  fi
  local text=$(<$draft)
  if [[ -z ${text//[[:space:]]/} ]]; then
    command rm -f $draft
    print -r -- "tell: empty, nothing sent"
    return 1
  fi
  command mv -f $draft $dir/tell-last.md
  _side_note=$text
}

# `long-build && tell` sends the agent that whole line's result and the end of its
# output once it has finished; `tell` on a line of its own sends the command before
# it, and is not logged as a command itself. Words after it go along as a note, and
# `tell some words` on a line of its own sends only the words. The sending waits for
# precmd, when the result is logged and the recording whole.
#
# `tell -e [words]` (or `--editor`) opens $VISUAL or $EDITOR (default vi) on a draft,
# starting with any words; quitting with text in it makes that text the words.
# Quitting it empty, or with an error (`:cq`), sends nothing. The last text sent is
# kept in $SIDE_SPOOL/tell-last.md.
#
# `tell -p` (or `--push`) has this one message typed into the agent's terminal now, where
# the shell otherwise leaves it for the agent's next prompt (tmux, kitty). Options come
# first, in any order; `--` ends them, for words that start with a dash.
typeset -g _side_tell= _side_note= _side_edit= _side_now=
tell() {
  # Hands back the status it was called with, so that `make; tell` logs make's.
  local rc=$?
  _side_edit= _side_now=
  local help=
  while (( $# )); do
    case $1 in
      -e|--editor) _side_edit=1 ;;
      -p|--push) _side_now=1 ;;
      -h|--help) help=1 ;;
      --) shift; break ;;
      *) break ;;
    esac
    shift
  done
  _side_note="$*"
  # On a line of its own: the first word, with nothing chained before or after it.
  local -a words=(${(z)_side_cmd})
  local word
  _side_tell=previous
  [[ ${words[1]} == tell ]] || _side_tell=this
  for word in $words; do
    case $word in
      ';'|';;'|'&'|'&&'|'&|'|'&!'|'||'|'('|')'|'{'|'}'|'|'|'|&') _side_tell=this ;;
    esac
  done
  # Help is printed here and sends nothing; on a line of its own it is not logged either.
  if [[ -n $help ]]; then
    [[ $_side_tell == previous ]] && _side_tell=help || _side_tell=
    _side_edit= _side_note= _side_now=
    "${_side_bin[@]}" --help | sed -n '/^side tell/,/^$/p'
  fi
  return $rc
}

# Typed here, `side`, `side new` and `side N` act for the agent's terminal, so they open a
# sibling shell and not one nested under this one. The owner stays out of the environment:
# an agent started in this shell has side shells of its own. This function is also what
# the hook's own notes call, and it runs the `side` that opened this shell, so a `side`
# typed here is that one too, even where PATH has another or none.
typeset -g _side_owner=${SIDE_OWNER-}
unset SIDE_OWNER
# `--push` (SIDE_PUSH=1) is kept the same way, and passed on to every `side` run here:
# the hook's notes, `tell`, and a sibling shell opened from this one.
typeset -g _side_push=${SIDE_PUSH-}
unset SIDE_PUSH
# The Host, the Viewer and the spool folder are this shell's own, kept the same way: an
# agent started here, in a tmux of its own say, picks its Host from where it runs.
typeset -g _side_host=${SIDE_HOST:-herdr} _side_viewer=${SIDE_VIEWER-}
typeset -g _side_state=${SIDE_STATE_DIR-}
unset SIDE_HOST SIDE_VIEWER SIDE_STATE_DIR
side() {
  SIDE_OWNER=$_side_owner SIDE_PUSH=$_side_push SIDE_HOST=$_side_host \
    SIDE_VIEWER=$_side_viewer SIDE_STATE_DIR=$_side_state "${_side_bin[@]}" "$@"
}

# Only with quiet commands pending, so an ordinary quit starts nothing.
_side_closed() {
  [[ -n ${SIDE_SPOOL-} ]] || return 0
  local -a pending=($SIDE_SPOOL/*.json(N))
  (( ${#pending} )) && side note --shell ${SIDE_SLOT:-1} --closed
  return 0
}

preexec_functions+=(_side_preexec)
zshexit_functions+=(_side_closed _side_not_running)
precmd_functions=(_side_precmd $precmd_functions)
