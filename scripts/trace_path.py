#!/usr/bin/env python3
"""Follow one path through an ext4 image by reading raw bytes, the way a lookup walks the disk.

Reads the superblock, the group descriptors, each inode on the way and each directory
block it needs, and prints every step as hexdump lines with the decoded fields.
No value is taken from debugfs.

  trace_path.py --image fixtures/round2.img [--save-blocks DIR]   read the image itself
  trace_path.py --blocks DIR                                      read blocks saved earlier
  ... --check debugfs.txt        print a comparison with debugfs/dumpe2fs output (written by
                                 path_debugfs.sh) instead of the trace; exit 1 on a mismatch

--save-blocks writes superblock.hex and block_<n>.hex (plain hex, as `xxd -p` prints) for
every block that was read. In the saved superblock the s_last_mounted field (0x88-0xc7, the
mount path on the machine that made the image) is zeroed; the walk does not read it.

Limits: extents must sit in the inode (depth 0), and an indexed directory must have a
one-level HTree with the half_md4 hash. Anything else stops with a message.
"""
import argparse
import re
import struct
import sys
from pathlib import Path

DEFAULT_PATH = "/leaf/short13/file_00000001"
M = 0xFFFFFFFF
EXTENTS_FL, INDEX_FL = 0x80000, 0x1000


class Source:
    """Blocks from an image file or from saved hex files; optionally saves what was read."""

    def __init__(self, image, blocks, save):
        self.image = open(image, "rb") if image else None
        self.blocks = Path(blocks) if blocks else None
        self.save = Path(save) if save else None
        if self.save:
            self.save.mkdir(parents=True, exist_ok=True)
        self.block_size = None
        self.cache = {}

    def _get(self, name, offset, length):
        if name not in self.cache:
            if self.image:
                self.image.seek(offset)
                data = self.image.read(length)
            else:
                path = self.blocks / (name + ".hex")
                if not path.exists():
                    sys.exit("missing saved block: %s" % path)
                data = bytes.fromhex(path.read_text())
            if len(data) != length:
                sys.exit("%s: read %d bytes, expected %d" % (name, len(data), length))
            if self.save:
                kept = data
                if name == "superblock":
                    kept = data[:0x88] + bytes(0x40) + data[0xC8:]
                text = kept.hex()
                self.save.joinpath(name + ".hex").write_text(
                    "".join(text[i:i + 60] + "\n" for i in range(0, len(text), 60)))
            self.cache[name] = data
        return self.cache[name]

    def superblock(self):
        return self._get("superblock", 1024, 1024)

    def block(self, number):
        return self._get("block_%d" % number, number * self.block_size, self.block_size)


def dump(data, start, length, base=0):
    """hexdump -C style lines for data[start:start+length]; start must be a multiple of 16."""
    out = []
    for off in range(start, start + length, 16):
        c = data[off:off + 16]
        left = " ".join("%02x" % b for b in c[:8])
        right = " ".join("%02x" % b for b in c[8:])
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in c)
        out.append("%08x  %-23s  %-23s  |%s|" % (base + off, left, right, text))
    return "\n".join(out)


def u16(d, o):
    return struct.unpack_from("<H", d, o)[0]


def u32(d, o):
    return struct.unpack_from("<I", d, o)[0]


def dirents(block, start=0):
    off = start
    while off + 8 <= len(block):
        ino, rec, nlen, ftype = struct.unpack_from("<IHBB", block, off)
        if rec < 8:
            break
        yield off, ino, rec, nlen, ftype, block[off + 8:off + 8 + nlen].decode("ascii", "replace")
        off += rec


# ---- half_md4 directory hash, after fs/ext4/hash.c ----------------------------------------------
def rol(x, s):
    return ((x << s) | (x >> (32 - s))) & M


def half_md4_transform(buf, inp):
    a, b, c, d = buf
    f = lambda x, y, z: z ^ (x & (y ^ z))
    g = lambda x, y, z: ((x & y) + ((x ^ y) & z)) & M
    h = lambda x, y, z: x ^ y ^ z
    k2, k3 = 0o13240474631, 0o15666365641

    def rnd(fn, a, b, c, d, x, s):
        return rol((a + fn(b, c, d) + x) & M, s)

    for i, s in ((0, 3), (1, 7), (2, 11), (3, 19), (4, 3), (5, 7), (6, 11), (7, 19)):
        a = rnd(f, a, b, c, d, inp[i], s)
        a, b, c, d = d, a, b, c
    for i, s in ((1, 3), (3, 5), (5, 9), (7, 13), (0, 3), (2, 5), (4, 9), (6, 13)):
        a = rnd(g, a, b, c, d, (inp[i] + k2) & M, s)
        a, b, c, d = d, a, b, c
    for i, s in ((3, 3), (7, 9), (2, 11), (6, 15), (1, 3), (5, 9), (0, 11), (4, 15)):
        a = rnd(h, a, b, c, d, (inp[i] + k3) & M, s)
        a, b, c, d = d, a, b, c
    return [(buf[0] + a) & M, (buf[1] + b) & M, (buf[2] + c) & M, (buf[3] + d) & M]


def str2hashbuf(msg, num, signed):
    length = len(msg)
    pad = (length | (length << 8)) & M
    pad = (pad | (pad << 16)) & M
    out, val = [], pad
    for i, byte in enumerate(msg[:num * 4]):
        char = byte - 256 if signed and byte > 127 else byte
        val = (char + (val << 8)) & M
        if i % 4 == 3:
            out.append(val)
            val = pad
            num -= 1
    num -= 1
    if num >= 0:
        out.append(val)
    while num > 0:
        out.append(pad)
        num -= 1
    return out


def dirhash_half_md4(name, seed, signed=True):
    buf = list(seed) if any(seed) else [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476]
    rest = name
    while True:
        buf = half_md4_transform(buf, str2hashbuf(rest, 8, signed))
        rest = rest[32:]
        if not rest:
            break
    return buf[1] & ~1 & M, buf[2]


# ---- the walk ------------------------------------------------------------------------------------
def walk(src, target):
    """Return (text, facts): the printed trace and the decoded values for --check."""
    out = []
    w = out.append
    facts = {"inodes": [], "names": []}
    w("경로: /" + "/".join(target) + "   (블록 번호와 오프셋은 모두 아래 바이트에서 읽은 값)\n\n")

    # 1. superblock
    sb = src.superblock()
    magic = u16(sb, 0x38)
    if magic != 0xEF53:
        sys.exit("not an ext2/3/4 superblock: magic 0x%04x" % magic)
    bsize = 1024 << u32(sb, 0x18)
    src.block_size = bsize
    bpg, ipg = u32(sb, 0x20), u32(sb, 0x28)
    isize = u16(sb, 0x58)
    incompat = u32(sb, 0x60)
    dsize = u16(sb, 0xFE) if incompat & 0x80 else 32
    seed = struct.unpack_from("<4I", sb, 0xEC)
    signed = not u32(sb, 0x160) & 0x2          # s_flags: unsigned directory hash
    w("[1] superblock  이미지의 1024바이트 위치부터 1024바이트  (dd bs=1024 skip=1 count=1)\n")
    w(dump(sb, 0x00, 0x40, 0x400) + "\n" + dump(sb, 0x50, 0x10, 0x400) + "\n" + dump(sb, 0xE0, 0x20, 0x400) + "\n")
    w("    0x38 s_magic = 0x%04X   0x18 s_log_block_size = %d -> 블록 크기 %d\n" % (magic, u32(sb, 0x18), bsize))
    w("    0x00 s_inodes_count = %d   0x04 s_blocks_count = %d\n" % (u32(sb, 0), u32(sb, 4)))
    w("    0x20 s_blocks_per_group = %d   0x28 s_inodes_per_group = %d\n" % (bpg, ipg))
    w("    0x58 s_inode_size = %d   0xFE s_desc_size = %d   0x60 s_feature_incompat = 0x%x (64bit %s)\n" % (
        isize, u16(sb, 0xFE), incompat, "켜짐" if incompat & 0x80 else "꺼짐"))
    w("    0xEC s_hash_seed = %s   0xFC s_def_hash_version = %d (1 = half_md4)\n\n" % (
        " ".join("%08x" % s for s in seed), sb[0xFC]))
    first_data = u32(sb, 0x14)
    groups = -(-(u32(sb, 4) - first_data) // bpg)
    facts.update(block_size=bsize, blocks_per_group=bpg, inodes_per_group=ipg, inode_size=isize, desc_size=dsize)

    # 2. group descriptors
    gdt_start = first_data + 1

    def descriptor(g):
        data = src.block(gdt_start + g * dsize // bsize)
        o = g * dsize % bsize
        high = (u32(data, o + 0x28) << 32) if dsize >= 64 else 0
        return data, o, u32(data, o + 8) | high

    shown = min(groups, 16)
    w("[2] 그룹 디스크립터  블록 %d  (dd bs=%d skip=%d count=1), 디스크립터 하나 %d바이트, 그룹 %d개\n" % (
        gdt_start, bsize, gdt_start, dsize, groups))
    facts["inode_table"] = {}
    for g in range(shown):
        data, o, table = descriptor(g)
        facts["inode_table"][g] = table
        w(dump(data, o, 16) + "\n")
        w("    그룹 %d: 0x%02x bg_block_bitmap = %d   bg_inode_bitmap = %d   bg_inode_table = %d\n" % (
            g, o, u32(data, o), u32(data, o + 4), table))
    if shown < groups:
        w("    (그룹 %d개 중 앞의 %d개만 적었다)\n" % (groups, shown))
    w("\n")

    def show_inode(n, label, path):
        g, idx = divmod(n - 1, ipg)
        table = descriptor(g)[2]
        byte = idx * isize
        b, off = table + byte // bsize, byte % bsize
        data = src.block(b)
        ino = data[off:off + isize]
        mode, size, flags = u16(ino, 0), u32(ino, 4), u32(ino, 0x20)
        w("%s inode %d  (%d - 1) / %d = 그룹 %d, 나머지 %d -> 그 그룹 inode 테이블(블록 %d)에서 %d x %d바이트 뒤 = 블록 %d, 오프셋 0x%03x\n" % (
            label, n, n, ipg, g, idx, table, idx, isize, b, off))
        w(dump(data, off, 0x40) + "\n")
        kind = {0x4: "디렉터리", 0x8: "일반 파일"}.get(mode >> 12, "기타")
        w("    0x00 i_mode = 0x%04x (%s, 권한 %o)   0x04 i_size = %d   0x1a i_links_count = %d   0x20 i_flags = 0x%x%s\n" % (
            mode, kind, mode & 0o7777, size, u16(ino, 0x1A), flags,
            " (EXTENTS" + (" | INDEX = HTree 사용" if flags & INDEX_FL else "") + ")" if flags & EXTENTS_FL else ""))
        ext = None
        if flags & EXTENTS_FL:
            eh_magic, entries, _, depth = struct.unpack_from("<HHHH", ino, 0x28)
            w("    0x28 extent 머리: magic 0x%04x, 항목 %d개, 깊이 %d\n" % (eh_magic, entries, depth))
            if eh_magic == 0xF30A and depth == 0:
                ext = []
                for i in range(entries):
                    lblk, length, hi, lo = struct.unpack_from("<IHHI", ino, 0x28 + 12 + 12 * i)
                    ext.append((lblk, length, (hi << 32) | lo))
                    w("    extent %d: 논리 블록 %d부터 %d개 -> 물리 블록 %d~%d\n" % (i, lblk, length, ext[-1][2], ext[-1][2] + length - 1))
        w("\n")
        facts["inodes"].append(dict(path=path, number=n, group=g, block=b, offset=off, flags=flags, extents=ext))
        return dict(number=n, kind=kind, size=size, flags=flags, extents=ext)

    def lmap(inode, lb):
        if inode["extents"] is None:
            sys.exit("inode %d: block map is not a depth-0 extent list; not supported" % inode["number"])
        for lblk, length, phys in inode["extents"]:
            if lblk <= lb < lblk + length:
                return phys + lb - lblk
        sys.exit("inode %d: logical block %d is not mapped" % (inode["number"], lb))

    def linear_lookup(inode, name, step):
        for lb in range(inode["size"] // bsize):
            b = lmap(inode, lb)
            data = src.block(b)
            ents = [e for e in dirents(data) if e[1] and e[3]]
            if not any(e[5] == name for e in ents):
                continue
            w("[%d] 디렉터리 블록 %d  (dd bs=%d skip=%d count=1)\n" % (step, b, bsize, b))
            used = max(e[0] + 8 + e[3] for e in ents)          # the last entry's rec_len runs to the block end
            w(dump(data, 0, (used + 15) // 16 * 16) + "\n")
            for off, i, rec, nlen, ft, nm in ents:
                w("    0x%03x  inode %-6d rec_len %-5d name_len %-3d type %d  %s%s\n" % (
                    off, i, rec, nlen, ft, nm, "   <- 찾는 이름" if nm == name else ""))
            child = next(e[1] for e in ents if e[5] == name)
            w("    '%s' -> inode %d\n\n" % (name, child))
            return child
        sys.exit("'%s' is not in directory inode %d" % (name, inode["number"]))

    def htree_lookup(inode, name, step, path):
        rootb = lmap(inode, 0)
        root = src.block(rootb)
        version, levels = root[0x1C], root[0x1E]
        if version != 1 or levels != 0:
            sys.exit("HTree with hash version %d, %d indirect levels; only half_md4 with one level is supported" % (version, levels))
        h, minor = dirhash_half_md4(name.encode(), seed, signed)
        w("[%d] HTree 루트 = 디렉터리의 논리 블록 0 = 블록 %d  (dd bs=%d skip=%d count=1)\n" % (step, rootb, bsize, rootb))
        w(dump(root, 0, 0x40) + "\n")
        dot, dotdot = list(dirents(root))[:2]
        w("    0x000  '.'  inode %d rec_len %d      0x00c  '..' inode %d rec_len %d (블록 끝까지)\n" % (dot[1], dot[2], dotdot[1], dotdot[2]))
        w("    0x018  dx_root_info: hash_version %d (half_md4), info_length %d, indirect_levels %d\n" % (version, root[0x1D], levels))
        limit, count = u16(root, 0x20), u16(root, 0x22)
        entries = [(0, u32(root, 0x24))] + [(u32(root, 0x20 + 8 * i), u32(root, 0x24 + 8 * i)) for i in range(1, count)]
        w("    0x020  limit %d, count %d, 첫 항목(해시 0부터) -> 블록 %d\n" % (limit, count, entries[0][1]))
        w("    이름 '%s'의 해시(half_md4, 시드는 superblock의 s_hash_seed) = 0x%08x (minor 0x%08x)\n" % (name, h, minor))
        k = max(i for i, (start, _) in enumerate(entries) if start <= h)
        low = entries[k][0]
        high = entries[k + 1][0] if k + 1 < count else None
        o = 0x20 + 8 * k
        w(dump(root, o // 16 * 16, 0x20) + "\n")
        w("    항목 %d (0x%03x): 해시 0x%08x 이상, %s 미만 -> 디렉터리의 논리 블록 %d\n" % (
            k, o, low, "0x%08x" % high if high is not None else "끝", entries[k][1]))
        leafb = lmap(inode, entries[k][1])
        w("    논리 블록 %d -> 물리 블록 %d (inode의 extent로 변환)\n\n" % (entries[k][1], leafb))

        leaf = src.block(leafb)
        ents = [e for e in dirents(leaf) if e[1] and e[3]]
        pos = next((i for i, e in enumerate(ents) if e[5] == name), None)
        if pos is None:
            sys.exit("'%s' is not in leaf block %d (a hash chain into the next leaf is not followed)" % (name, leafb))
        off, child, rec, nlen, ft, nm = ents[pos]
        w("[%d] 리프 블록 %d  (dd bs=%d skip=%d count=1), 항목 %d개\n" % (step + 1, leafb, bsize, leafb, len(ents)))
        w(dump(leaf, 0, 0x30) + "\n    ...\n" + dump(leaf, off // 16 * 16, (off % 16 + rec + 15) // 16 * 16) + "\n")
        w("    앞에서부터 %d번째 항목 (0x%03x): inode %d, rec_len %d, name_len %d, type %d, 이름 %s\n" % (pos + 1, off, child, rec, nlen, ft, nm))
        w("    이 항목에 닿기까지 앞의 %d개 항목과 먼저 비교한다\n\n" % pos)

        # every name in this leaf must hash into the leaf's range, or the hash code above is wrong
        top = high if high is not None else 1 << 32
        outside = sum(1 for e in ents if not low <= dirhash_half_md4(e[5].encode(), seed, signed)[0] < top)
        facts["htree"] = dict(path=path, limit=limit, count=count, entry=k, low=low, high=high, logical=entries[k][1],
                              root_block=rootb, leaf_block=leafb, name=name, hash=h, minor=minor, seed=seed,
                              leaf_entries=len(ents), outside=outside)
        return child

    number, step, path = 2, 3, ""
    for name in target:
        inode = show_inode(number, "[%d]" % step, path or "/")
        step += 1
        if inode["kind"] != "디렉터리":
            sys.exit("%s is not a directory" % (path or "/"))
        if inode["flags"] & INDEX_FL:
            child = htree_lookup(inode, name, step, path or "/")
            step += 2
        else:
            child = linear_lookup(inode, name, step)
            step += 1
        facts["names"].append((path or "/", name, child))
        number, path = child, path + "/" + name
    last = show_inode(number, "[%d]" % step, path)
    w("끝: /%s 는 inode %d, 크기 %d바이트인 %s이다.\n" % ("/".join(target), number, last["size"], last["kind"]))
    return "".join(out), facts


# ---- comparison with debugfs / dumpe2fs output ----------------------------------------------------
def check(facts, text):
    sections = {}
    for part in re.split(r"^### ", text, flags=re.M)[1:]:
        title, _, body = part.partition("\n")
        sections[title.strip()] = body
    rows = []

    def add(label, ours, theirs):
        rows.append((label, ours, theirs))

    def field(section, pattern, convert=int):
        found = re.search(pattern, sections.get(section, ""), flags=re.M)
        return convert(found.group(1)) if found else None

    head = "dumpe2fs -h"
    add("블록 크기", facts["block_size"], field(head, r"^Block size:\s+(\d+)"))
    add("그룹당 블록 수", facts["blocks_per_group"], field(head, r"^Blocks per group:\s+(\d+)"))
    add("그룹당 inode 수", facts["inodes_per_group"], field(head, r"^Inodes per group:\s+(\d+)"))
    add("inode 크기", facts["inode_size"], field(head, r"^Inode size:\s+(\d+)"))
    add("그룹 디스크립터 크기", facts["desc_size"], field(head, r"^Group descriptor size:\s+(\d+)"))
    for g, table in sorted(facts["inode_table"].items()):
        add("그룹 %d의 inode 테이블" % g, table,
            field("dumpe2fs groups", r"^Group %d:.*\n(?:  .*\n)*?  Inode table at (\d+)-" % g))

    def extent_text(ext):
        return ", ".join("(%d):%d" % (l, p) if n == 1 else "(%d-%d):%d-%d" % (l, l + n - 1, p, p + n - 1) for l, n, p in ext)

    names = {parent + ("" if parent == "/" else "/") + name: (parent, name, child) for parent, name, child in facts["names"]}
    tree = facts.get("htree")
    for inode in facts["inodes"]:
        path = inode["path"]
        spec = "<2>" if path == "/" else path
        where = re.search(r"block group (\d+)\s+located at block (\d+), offset 0x([0-9a-f]+)", sections.get("imap " + spec, ""))
        place = "그룹 %d, 블록 %d, 오프셋 0x%03x"
        add("inode %d의 위치" % inode["number"], place % (inode["group"], inode["block"], inode["offset"]),
            place % (int(where.group(1)), int(where.group(2)), int(where.group(3), 16)) if where else None)
        is_dir = any(parent == path for parent, _, _ in facts["names"])
        if is_dir:
            if inode["flags"] & INDEX_FL:
                add("inode %d의 i_flags" % inode["number"], "0x%x" % inode["flags"],
                    field("stat " + spec, r"Flags: (0x[0-9a-f]+)", str))
            add("inode %d의 extent" % inode["number"], extent_text(inode["extents"]),
                field("stat " + spec, r"^EXTENTS:\n(.*)$", str.strip))
        if tree and tree["path"] == path:
            add("논리 블록 0, %d의 물리 블록" % tree["logical"], (tree["root_block"], tree["leaf_block"]),
                (field("bmap %s 0" % path, r"^(\d+)\s*$"), field("bmap %s %d" % (path, tree["logical"]), r"^(\d+)\s*$")))
            # the seed is stored as 16 bytes; debugfs takes them written as a UUID
            raw = struct.pack("<4I", *tree["seed"]).hex()
            seed = "-".join((raw[:8], raw[8:12], raw[12:16], raw[16:20], raw[20:]))
            hashed = re.search(r"is 0x([0-9a-f]+) \(minor 0x([0-9a-f]+)\)",
                               sections.get("dx_hash -h half_md4 -s %s %s" % (seed, tree["name"]), ""))
            add("이름 %s의 해시 (major, minor)" % tree["name"], ("0x%08x" % tree["hash"], "0x%08x" % tree["minor"]),
                ("0x" + hashed.group(1), "0x" + hashed.group(2)) if hashed else None)
            dump_section = "htree_dump %s (root node)" % path
            entry = re.search(r"^Entry #%d: Hash 0x([0-9a-f]+), block (\d+)\n(?:Entry #%d: Hash 0x([0-9a-f]+))?" % (
                tree["entry"], tree["entry"] + 1), sections.get(dump_section, ""), flags=re.M)
            span = lambda low, high, block: "해시 0x%08x 이상 %s 미만 -> 논리 블록 %d" % (
                low, "0x%08x" % high if high is not None else "끝", block)
            add("HTree 루트 항목 %d" % tree["entry"], span(tree["low"], tree["high"], tree["logical"]),
                span(int(entry.group(1), 16), int(entry.group(3), 16) if entry.group(3) else None, int(entry.group(2))) if entry else None)
            add("HTree 루트의 count, limit", (tree["count"], tree["limit"]),
                (field(dump_section, r"^Number of entries \(count\): (\d+)"), field(dump_section, r"^Number of entries \(limit\): (\d+)")))
        if path in names:
            parent, name, child = names[path]
            if tree and tree["path"] == parent:
                theirs = field("stat " + path, r"^Inode: (\d+)\s")
            else:
                theirs = field("ls -l " + parent, r"^\s*(\d+)\s+\d+ \(\d+\)\s.*\s%s\s*$" % re.escape(name))
            add("%s -> inode" % name, child, theirs)

    lines, bad = [], 0
    for label, ours, theirs in rows:
        same = ours == theirs
        bad += not same
        show = lambda v: ", ".join(str(x) for x in v) if isinstance(v, tuple) else str(v)
        lines.append("%s  %s: %s%s" % ("일치" if same else "다름", label, show(ours), "" if same else "   (debugfs: %s)" % show(theirs)))
    lines.append("")
    lines.append("바이트에서 읽은 값 %d개 중 %d개가 debugfs·dumpe2fs 출력과 같다." % (len(rows), len(rows) - bad))
    if tree:
        lines.append("해시 계산 확인: 리프 블록 %d의 이름 %d개 중 해시가 그 블록의 범위를 벗어난 것 %d개." % (
            tree["leaf_block"], tree["leaf_entries"], tree["outside"]))
        bad += tree["outside"]
    return "\n".join(lines) + "\n", bad


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--image", help="ext4 image file to read")
    where.add_argument("--blocks", help="directory of saved superblock.hex and block_<n>.hex")
    parser.add_argument("--save-blocks", metavar="DIR", help="save every block that was read as hex")
    parser.add_argument("--path", default=DEFAULT_PATH, help="absolute path inside the image (default %(default)s)")
    parser.add_argument("--check", metavar="FILE", help="debugfs/dumpe2fs output from path_debugfs.sh to compare with")
    args = parser.parse_args()
    target = [part for part in args.path.split("/") if part]
    if not args.path.startswith("/") or not target:
        parser.error("--path must be an absolute path to a name")
    text, facts = walk(Source(args.image, args.blocks, args.save_blocks), target)
    if args.check:
        report, bad = check(facts, Path(args.check).read_text())
        sys.stdout.write(report)
        sys.exit(1 if bad else 0)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
