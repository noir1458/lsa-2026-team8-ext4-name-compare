#!/usr/bin/env python3
"""디렉터리 크기 실험 요약과 그림: 파일 100, 1천, 1만, 10만 개에서 원본과 패치를 비교한다.

1~4차는 디렉터리마다 파일 10,000개 한 가지 크기로만 쟀다. 여기서는 패치 효과가 큰 두 이름
모양(번호형, 긴 공통 접두사)을 네 가지 크기로 만들어(fixtures/sizes.img) 같은 절차로 쟀다.
커널마다 4번 부팅, 부팅마다 크기별로 이름 조회 10라운드와 ls -l 20회.

results/sizesweep/sessions/<세션>/ 의 lookup-n<크기>/summary.csv, lookup-n<크기>/presence.csv,
ls-n<크기>/ls.csv, state.txt 를 읽어 analysis/ 에 아래 파일을 만든다.

  summary_sizesweep_change.csv  크기·이름 모양마다 세션 중앙값의 중앙값, 변화율, 범위 겹침, 블록별 변화율
  summary_sizesweep_state.csv   세션마다 VM 속도(120바이트 비교 한 번, ns)
  fig9_sizesweep_lookup.png     크기별 이름 조회 시간

블록 하나(s1..s4)에서 두 커널이 같은 시드를 쓴다. 세션 하나를 점 하나로 본다.
실행: python3 analysis/analyze_sizesweep.py   (matplotlib 필요)
"""
import csv
import glob
import os
import re
import statistics

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

import analyze_round3 as r3
from analyze import INK, INK2, MUTED, GRID, SURFACE

SESSIONS = os.path.join(r3.ROOT, "results", "sizesweep", "sessions")
SIZES = [(100, "100개"), (1000, "1천 개"), (10000, "1만 개"), (100000, "10만 개")]
CASES = [("short13", "번호형 (file_00000000)"), ("long128", "긴 공통 접두사 (120바이트 + 번호)")]
BASE, NEW = "5.4.214-b0", "5.4.214-tail"
KERNELS = [(BASE, "원본", "#104281"), (NEW, "패치", "#eb6834")]


def sessions():
    found = {}
    for path in sorted(glob.glob(os.path.join(SESSIONS, "*"))):
        with open(os.path.join(path, "exit")) as f:
            if f.read().strip() != "0":
                raise SystemExit("session did not finish: " + path)
        with open(os.path.join(path, "uname.txt")) as f:
            found[os.path.basename(path)] = (f.read().split()[2], path)
    return found


def load(found):
    """data[(measure, size, case, mode)][kernel][session] = values of that session"""
    data = {}

    def add(measure, size, case, mode, kernel, name, value):
        data.setdefault((measure, size, case, mode), {}).setdefault(kernel, {}).setdefault(name, []).append(value)

    for name, (kernel, path) in found.items():
        for size, _ in SIZES:
            with open(os.path.join(path, "lookup-n%d" % size, "summary.csv"), newline="") as f:
                for r in csv.DictReader(f):
                    if int(r["errors"]):
                        raise SystemExit("lookup error in %s n%d" % (name, size))
                    if r["kernel"] != kernel or int(r["queries"]) != 2 * size:
                        raise SystemExit("unexpected row in %s n%d" % (name, size))
                    add("lookup_us", size, r["case"], r["cache"], kernel, name,
                        int(r["elapsed_ns"]) / int(r["queries"]) / 1000)
            with open(os.path.join(path, "lookup-n%d" % size, "presence.csv"), newline="") as f:
                for r in csv.DictReader(f):
                    for kind in ("exists", "missing"):
                        add(kind + "_us", size, r["case"], r["cache"], kernel, name,
                            float(r[kind + "_median_ns"]) / 1000)
                        add(kind + "_mean_us", size, r["case"], r["cache"], kernel, name,
                            float(r[kind + "_mean_ns"]) / 1000)
            with open(os.path.join(path, "ls-n%d" % size, "ls.csv"), newline="") as f:
                for r in csv.DictReader(f):
                    if int(r["entries"]) != size:
                        raise SystemExit("unexpected entry count in %s n%d" % (name, size))
                    add("ls_ms", size, r["case"], r["mode"], kernel, name, int(r["elapsed_ns"]) / 1e6)
    return data


def ls_hashes(found):
    """ls -l 출력 해시가 크기·이름 모양마다 하나인지(두 커널이 같은 목록을 냈는지) 본다."""
    seen = {}
    for name, (_, path) in found.items():
        for size, _ in SIZES:
            with open(os.path.join(path, "ls-n%d" % size, "ls.csv"), newline="") as f:
                for r in csv.DictReader(f):
                    seen.setdefault((size, r["case"]), set()).add(r["output_sha256"])
    bad = {k: len(v) for k, v in seen.items() if len(v) != 1}
    if bad:
        raise SystemExit("ls output differs: %r" % bad)
    return len(seen)


def write_change(path, data):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["measure", "files", "case", "mode", "base_sessions", "new_sessions", "base_median",
                    "new_median", "change_pct", "session_ranges_overlap", "block_changes_pct", "new_faster_blocks"])
        for (measure, size, case, mode), per in sorted(data.items()):
            a, b, am, bm, ch, ov, pairs = r3.compare(per, BASE, NEW)
            digits = "%.3f" if measure != "ls_ms" else "%.2f"
            w.writerow([measure, size, case, mode, " ".join(digits % v for _, v in sorted(a.items())),
                        " ".join(digits % v for _, v in sorted(b.items())), digits % am, digits % bm,
                        "%.1f" % (100 * ch), "yes" if ov else "no",
                        " ".join("%+.1f" % (100 * v) for _, v in sorted(pairs.items())),
                        "%d/%d" % (sum(v < 0 for v in pairs.values()), len(pairs))])


def write_state(path, found):
    rows = []
    for name, (kernel, p) in sorted(found.items()):
        with open(os.path.join(p, "state.txt")) as f:
            v = [float(x) for x in re.findall(r"len 120: ([\d.]+)", f.read())]
        rows.append([name, kernel] + ["%.2f" % x for x in v])
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["session", "kernel", "start_ns"] + ["lookup_n%d_done_ns" % s for s, _ in SIZES] + ["end_ns"])
        w.writerows(rows)
    flat = [float(x) for r in rows for x in r[2:]]
    print("speed check: %d sessions, %.1f~%.1f ns per 120-byte compare" % (len(rows), min(flat), max(flat)))


def figure(path, data):
    fig, axes = plt.subplots(1, len(CASES), figsize=(4.3 * len(CASES) + 0.6, 4.4), dpi=200, facecolor=SURFACE,
                             squeeze=False)
    fig.subplots_adjust(left=0.07, right=0.98, top=0.74, bottom=0.17, wspace=0.2)
    fig.text(0.01, 0.95, "디렉터리 크기에 따른 이름 조회 시간 (원본과 패치)", fontsize=13, fontweight="bold",
             color=INK, va="top")
    fig.text(0.01, 0.87, "dentry 캐시를 비운 뒤 이름 하나를 찾는 시간. 파일 수만 다르고 나머지 절차는 같다", fontsize=9,
             color=INK2, va="top")
    for j, (case, label) in enumerate(CASES):
        ax = axes[0][j]
        ax.set_facecolor(SURFACE)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        ax.tick_params(length=0, labelsize=8, labelcolor=MUTED)
        ax.grid(axis="y", color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)
        top = 0
        for i, (size, _) in enumerate(SIZES):
            per = data[("lookup_us", size, case, "warmdir")]
            for k, (kernel, _, color) in enumerate(KERNELS):
                x = i + (k - 0.5) * 0.36
                vals = list(r3.per_block(per[kernel]).values())
                top = max(top, max(vals))
                ax.scatter([x] * len(vals), vals, s=14, color=color, zorder=3)
                ax.plot([x - 0.14, x + 0.14], [statistics.median(vals)] * 2, color=color, linewidth=2, zorder=2)
        for i, (size, _) in enumerate(SIZES):
            per = data[("lookup_us", size, case, "warmdir")]
            _, _, _, _, ch, ov, _ = r3.compare(per, BASE, NEW)
            ax.text(i, top * 1.1, "%+.1f%%" % (100 * ch), ha="center", fontsize=9,
                    color=INK if not ov else MUTED, fontweight="bold")
        ax.set_xticks(range(len(SIZES)))
        ax.set_xticklabels(["파일 " + s[1] for s in SIZES], fontsize=8, color=INK2)
        ax.set_xlim(-0.6, len(SIZES) - 0.4)
        ax.set_ylim(0, top * 1.25)
        ax.set_title(label, fontsize=9, color=INK, pad=8)
        if j == 0:
            ax.set_ylabel("µs / 이름", fontsize=8, color=MUTED)
    for k, (_, klabel, color) in enumerate(KERNELS):
        fig.text(0.80 + 0.09 * k, 0.95, "■ " + klabel, fontsize=9, color=color, va="top")
    fig.text(0.01, 0.02, "Linux 5.4.214 · ext4 · 커널마다 4번 부팅 · 점 하나 = 부팅 한 번의 중앙값 · "
             "숫자는 원본→패치 변화(회색 = 범위 겹침)", fontsize=7, color=MUTED)
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def main():
    found = sessions()
    per_kernel = {}
    for name, (kernel, _) in found.items():
        per_kernel.setdefault(kernel, []).append(name)
    print("sessions:", {k: sorted(v) for k, v in sorted(per_kernel.items())})
    data = load(found)
    print("ls outputs: %d directories, one hash each" % ls_hashes(found))
    out = os.path.join(r3.OUT, "summary_sizesweep_change.csv")
    write_change(out, data)
    write_state(os.path.join(r3.OUT, "summary_sizesweep_state.csv"), found)
    figure(os.path.join(r3.OUT, "fig9_sizesweep_lookup.png"), data)
    with open(out) as f:
        for r in csv.DictReader(f):
            print(r["measure"], r["files"], r["case"], r["mode"], r["base_median"], "->", r["new_median"],
                  r["change_pct"] + "%", "overlap=" + r["session_ranges_overlap"], r["block_changes_pct"])


if __name__ == "__main__":
    main()
