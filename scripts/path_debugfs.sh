#!/usr/bin/env bash
# Print what debugfs and dumpe2fs say about /leaf/short13/file_00000001 in a test image,
# to compare with the values trace_path.py reads from the raw bytes (trace_path.py --check).
# Read-only. Needs e2fsprogs; no root if the image file is readable.
#
# Usage: path_debugfs.sh <image> [leaf-logical-block] > results/path_trace/debugfs.txt
#   leaf-logical-block is the directory block trace_path.py reports for the HTree leaf
#   (3 in the round 2 image, the default).
# The home directory in "Last mounted on" is printed as ~.
set -euo pipefail
img=${1:?image file}
leaf=${2:-3}
dir=/leaf/short13
name=file_00000001
[[ -r $img ]]
q() { echo "### $*"; debugfs -R "$*" "$img" 2>/dev/null; echo; }

echo "### sha256"
sha256sum "$img" | cut -d" " -f1
ls -l --time-style=long-iso "$img" | awk '{print $5, $6, $7}'
echo
echo "### dumpe2fs -h"
dumpe2fs -h "$img" 2>/dev/null | sed -E '/^Last mounted on:/s|/home/[^/]+|~|'
echo
echo "### dumpe2fs groups"
dumpe2fs "$img" 2>/dev/null | sed -n '/^Group 0:/,$p' | head -60
echo
q "stat <2>"; q "imap <2>"; q "ls -l /"
q "stat /leaf"; q "imap /leaf"; q "ls -l /leaf"
q "stat $dir"; q "imap $dir"
q "bmap $dir 0"; q "bmap $dir $leaf"
q "stat $dir/$name"; q "imap $dir/$name"
seed=$(dumpe2fs -h "$img" 2>/dev/null | awk '/^Directory Hash Seed:/ {print $4}')
q "dx_hash -h half_md4 -s $seed $name"
echo "### htree_dump $dir (root node)"
debugfs -R "htree_dump $dir" "$img" 2>/dev/null | awk 'NF == 0 {exit} {print}'
echo
