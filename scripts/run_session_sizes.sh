#!/usr/bin/env bash
# One boot session of the directory-size sweep: run on the VM as root after booting a
# kernel once. The same lookup and `ls -l` measurements as run_session.sh, repeated
# for directories of 100, 1,000, 10,000 and 100,000 files (fixtures/sizes.img).
#
# Usage: run_session_sizes.sh <work-dir> <expected-kernel> <session> <seed>
#   session: a new name such as s1-b0 or s1-tail (results/sizesweep/sessions/<session>)
#   seed:    use the same seed for both kernels' sessions in one block
#
# The image is mounted read-only, so every session sees the same directories.
# Per-query times of the 100,000-file directories take about 0.6 GB per session, so
# they are reduced to one row per trial (split_presence.py) and deleted before the
# session ends; that happens after every measurement is finished.
set -euo pipefail
root=${1:?work directory}
kernel=${2:?expected kernel}
session=${3:?session name}
seed=${4:?seed}
cd "$root"
[[ $EUID = 0 ]]
[[ $(uname -r) = "$kernel" ]]
image=fixtures/sizes.img
names=results/sizesweep/names
out="results/sizesweep/sessions/$session"
sizes="100 1000 10000 100000"
[[ ! -e $out ]] || { echo "session output exists: $out" >&2; exit 2; }
mkdir -p "$out"
trap 'echo $? > "$out/exit"' EXIT
mnt=fixtures/sizes-mount
if mountpoint -q "$mnt"; then echo "test image already mounted" >&2; exit 2; fi
state() {
  echo "$1 $(date +%Y-%m-%dT%H:%M:%S%z) $(taskset -c 0 bench/cpu_state | tr '\n' ' ')" >> "$out/state.txt"
}
uname -a > "$out/uname.txt"
cat /proc/cmdline > "$out/cmdline.txt"

mkdir -p "$mnt"
mount -o loop,ro,noatime "$image" "$mnt"
python3 scripts/wait_idle.py > "$out/settle.log"
python3 scripts/capture_environment.py > "$out/environment.json"
state start
for n in $sizes; do
  python3 scripts/run_lookup.py --expected-kernel "$kernel" --bench bench/lookup_bench \
    --fixtures "$mnt/n$n" --names "$names/n$n" --output "$out/lookup-n$n" \
    --rounds 10 --modes warmdir,warm --drop-caches 2 --cpu 0 --seed "$seed" --timeout 300 > "$out/lookup-n$n.log"
  state "lookup-n$n-done"
done
for n in $sizes; do
  python3 scripts/run_ls.py --expected-kernel "$kernel" --fixtures "$mnt/n$n" \
    --names "$names/n$n" --output "$out/ls-n$n" --reps 20 --cpu 0 --seed "$seed" > "$out/ls-n$n.log"
done
state end
umount "$mnt"
for n in $sizes; do
  python3 scripts/split_presence.py "$out/lookup-n$n" "$out/lookup-n$n/presence.csv" > /dev/null
  rm -f "$out/lookup-n$n"/trial_*.latencies.csv.gz
done
e2fsck -fn "$image" > "$out/sizes-fsck.log" 2>&1
