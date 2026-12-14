#!/usr/bin/env bash
# VM side: run the size-sweep sessions, one per boot, without the Mac.
# lsa-sizesweep.service starts this at every boot (and once by hand to begin).
# Lives at <work>/results/sizesweep/chain/chain_vm.sh next to plan.txt.
#   plan.txt  lines "session kernel seed"; next = index of the line to run (0-based)
#   chain.log progress; done / failed = final state; STOP = touch to stop at next boot
#   ALLOW_SLOW = touch to measure even when the VM is in its slow state
# Before every session it checks the CPU speed (bench/cpu_state, 57 ns when the VM is
# fast, about 465 ns when it is slow) and waits, checking once a minute, until the VM
# is fast; after 15 minutes it reboots and checks again, at most three times.
# It disables its own unit when the plan is finished or anything goes wrong, and it
# never reboots more than 2 x sessions + 6 times in total.
set -u
C=$(cd "$(dirname "$0")" && pwd)
W=$(cd "$C/../../.." && pwd)
S=$W/results/sizesweep/sessions
UNIT=lsa-sizesweep.service
GRUBCFG=${GRUBCFG:-/boot/grub/grub.cfg}
LIMIT=75        # ns for 120 equal bytes; the fast state gives 57, the slow state about 465
log() { echo "$(date '+[%m-%d %H:%M:%S]') $*" >> "$C/chain.log"; }
stop() { log "$1"; echo "$1" > "$C/$2"; systemctl disable "$UNIT" >> "$C/chain.log" 2>&1; exit 0; }
bump() { local n; n=$(cat "$C/$1" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$C/$1"; }
reboot_to() {   # $1 = kernel release, or "default"
  bump reboots
  [[ $(cat "$C/reboots") -le $MAXREBOOTS ]] || stop "FAIL: too many reboots" failed
  if [[ $1 != default ]]; then
    local u id
    u=$(findmnt -no UUID /)
    id="gnulinux-$1-advanced-$u"
    grep -q "$id" "$GRUBCFG" || stop "FAIL: no GRUB entry for $1" failed
    grub-reboot "gnulinux-advanced-$u>$id" || stop "FAIL: grub-reboot $1" failed
    grub-editenv list >> "$C/chain.log" 2>&1
  fi
  log "reboot -> $1"
  sync; sleep 2
  systemctl reboot
  exit 0
}

speed() {       # lowest "len 120" value of three runs
  local v best=999999 k
  for k in 1 2 3; do
    v=$(taskset -c 0 "$W/bench/cpu_state" | grep -o 'len 120: [0-9.]*' | awk '{ print $3 }')
    best=$(awk -v a="$best" -v b="${v:-999999}" 'BEGIN { print (b < a) ? b : a }')
  done
  echo "$best"
}
gate() {        # wait for the fast VM state before a session
  local waited=0 v
  while :; do
    [[ ! -e $C/STOP ]] || { log "STOP seen while waiting"; exit 0; }
    v=$(speed)
    if [[ -e $C/ALLOW_SLOW ]]; then log "speed check $v ns; ALLOW_SLOW is set"; return; fi
    if awk -v v="$v" -v l="$LIMIT" 'BEGIN { exit !(v < l) }'; then log "speed check $v ns (fast)"; return; fi
    [[ $waited -gt 0 ]] || log "WAIT: the VM is in its slow state ($v ns); checking once a minute"
    if [[ $waited -ge 15 && $(cat "$C/gate-reboots" 2>/dev/null || echo 0) -lt 3 ]]; then
      bump gate-reboots
      log "still slow after 15 minutes ($v ns); reboot and check again"
      reboot_to "$kernel"
    fi
    sleep 60
    waited=$((waited + 1))
  done
}

[[ $EUID = 0 || -n ${CHAIN_TEST:-} ]] || exit 1
[[ -e $C/plan.txt ]] || exit 0
[[ ! -e $C/STOP && ! -e $C/done && ! -e $C/failed ]] || exit 0
total=$(grep -c . "$C/plan.txt")
MAXREBOOTS=$((total * 2 + 6))
i=$(cat "$C/next" 2>/dev/null || echo 0)
log "boot: $(uname -r), next index $i of $total"
[[ $i -lt $total ]] || stop "chain done (nothing left)" done
read -r session kernel seed < <(sed -n "$((i + 1))p" "$C/plan.txt")
if [[ $(uname -r) != "$kernel" ]]; then
  bump "boot-try-$i"
  [[ $(cat "$C/boot-try-$i") -le 2 ]] || stop "FAIL: could not boot $kernel for $session" failed
  reboot_to "$kernel"
fi
if [[ -e $S/$session ]]; then
  mkdir -p "$S-bad"
  mv "$S/$session" "$S-bad/$session-$(date +%s)"
  log "moved aside an unfinished $session"
fi
gate
bump "run-try-$i"
try=$(cat "$C/run-try-$i")
[[ $try -le 3 ]] || stop "FAIL: $session tried three times" failed
log "start $session on $kernel (seed $seed, try $try)"
cd "$W" || stop "FAIL: no work directory" failed
timeout 3600 bash scripts/run_session_sizes.sh "$W" "$kernel" "$session" "$seed" > "$C/session-$session.log" 2>&1
rc=$?
ex=$(cat "$S/$session/exit" 2>/dev/null || echo none)
[[ $rc = 0 && $ex = 0 ]] || stop "FAIL: $session rc=$rc exit=$ex" failed
# CPU speed checks of this session (ns for 120 equal bytes): all of them must stay
# within -20% / +25% of the first finished session, or the session is measured again.
range=$(grep -o 'len 120: [0-9.]*' "$S/$session/state.txt" | awk 'NR == 1 { lo = hi = $3 } { if ($3 < lo) lo = $3; if ($3 > hi) hi = $3 } END { print lo + 0, hi + 0 }')
lo=${range% *}; hi=${range#* }
ref=$(cat "$C/ref_state" 2>/dev/null || echo "$lo")
if awk -v lo="$lo" -v hi="$hi" -v ref="$ref" 'BEGIN { exit !(ref > 0 && lo >= 0.8 * ref && hi <= 1.25 * ref) }'; then
  [[ -e $C/ref_state ]] || echo "$ref" > "$C/ref_state"
else
  mv "$S/$session" "$S/$session-odd$try"
  log "ODD SPEED $session cpu_state=$lo..$hi ns (reference $ref); measure again"
  reboot_to "$kernel"
fi
log "done $session cpu_state=$lo..$hi ns"
echo $((i + 1)) > "$C/next"
if [[ $((i + 1)) -lt $total ]]; then
  read -r _ nextk _ < <(sed -n "$((i + 2))p" "$C/plan.txt")
  reboot_to "$nextk"
fi
echo "finished" > "$C/done"
systemctl disable "$UNIT" >> "$C/chain.log" 2>&1
log "chain done; back to the default kernel"
reboot_to default
