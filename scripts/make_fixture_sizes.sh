#!/usr/bin/env bash
# Make the image for the directory-size sweep once, on the VM, as root: a new 1 GiB
# (sparse) ext4 image file with the two name shapes the patch helps most, at four
# directory sizes. Never touches a real disk.
#
# Usage: make_fixture_sizes.sh <work-dir>
#   fixtures/sizes.img   /n100, /n1000, /n10000, /n100000, each with short13 and long128
#   results/sizesweep/   names/n<size>/ (query lists), fixture-*.txt
#
# Same mkfs options and hash seed as make_fixture.sh; only the image size and the
# inode count differ (222,000 empty files need more than one 128 MiB image holds).
set -euo pipefail
root=${1:?work directory}
[[ $EUID = 0 && -d $root/scripts ]]
image="$root/fixtures/sizes.img"
out="$root/results/sizesweep"
mount_dir="$root/fixtures/sizes-mount"
sizes="100 1000 10000 100000"
cases=short13,long128
[[ ! -e $image && ! -e $mount_dir && ! -e $out/names ]] || { echo 'fresh destinations required' >&2; exit 2; }
mkdir -p "$root/fixtures" "$out/names"
mkdir "$mount_dir"
truncate -s 1G "$image"
mkfs.ext4 -q -F -b 4096 -I 256 -N 240000 -E lazy_itable_init=0,lazy_journal_init=0,hash_seed=11111111-2222-3333-4444-555555555555 "$image"
mount -o loop,noatime "$image" "$mount_dir"
for n in $sizes; do
  python3 "$root/scripts/make_names.py" --parent "$mount_dir/n$n" --output "$out/names/n$n" --files "$n" --cases "$cases"
done
for n in $sizes; do
  for name in ${cases//,/ }; do
    lsattr -d "$mount_dir/n$n/$name"
    stat -c '%n blocks_of_512=%b size=%s' "$mount_dir/n$n/$name"
  done
done > "$out/fixture-flags.txt"
tune2fs -l "$image" > "$out/fixture-filesystem.txt"
sync
umount "$mount_dir"
rmdir "$mount_dir"
e2fsck -fn "$image" > "$out/fixture-fsck.log" 2>&1
