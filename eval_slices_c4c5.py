"""
eval_slices_c4c5.py - Five-slice payload robustness for the robustness
corpora C4 (synthetic chat register) and C5 (real sensor readings).

The payload tables for C4 and C5 (eval_c4.py) use one input slice per
length, taken from the start of each test stream. This script repeats the
five-slice analysis that make_slices.py / Table 5 give for C1-C3: K = 5
disjoint slices per length, taken at several positions of each source, so
that the single-record verdict on real sensor readings can be reported as
a count over slices and a range rather than as one number.

  C5  kept lines of the Intel Lab file (same 8-field rule as
      make_c5_intel.py); slice k starts at kept line C5_STARTS[k], i.e. at
      different days and motes across the five-week trace. Slice 0 starts
      at line 0 and is byte-identical to corpus_c5/ (checked). Every slice
      is a few hundred lines long and the script refuses any slice that
      touches the training split (kept lines 1,000,000 .. 1,001,000, which
      contains the ~450 lines of s2_train_c5.txt), so no slice overlaps it.
  C4  the seeded generator stream (seed 20260830) continued past the
      original test pool; slice k is the k-th window of MAXN + 3,000
      characters after the 30,000-character training prefix. Slice 0 is
      byte-identical to corpus_c4/ (checked); all slices are disjoint from
      each other and from s2_train_c4.txt.

Scheme construction, artifacts and round-trip checks are those of
eval_c4.py (S2-dom and S3d-dom trained on s2_train_<c>.txt, S2-en and
S3d-en on the English training text), so slice 0 reproduces results_c4.csv
and results_c5.csv exactly.

Usage:  python3 eval_slices_c4c5.py [--input data.txt.gz] [--skip-c5]
        (run from the experiment directory, after make_c4_modern.py and
        make_c5_intel.py; data.txt.gz is the Intel Lab file)
Output: corpus_slices_c4/, corpus_slices_c5/   the slices (c4_<n>_s<k>.txt)
        results_slices_c4.csv, results_slices_c5.csv
            corpus,slice,start,length,scheme,zstandard_version,encoded_bytes,
            bpc,s1_dropped,roundtrip   (start = first kept line for C5,
            character offset in the generator stream for C4)
        corpus_slices_c5/PROVENANCE.txt   source hash and line ranges
        summary_slices.txt   per (corpus, length): slices on which each
            scheme beats S2-dom, S2-dom's bits/char range, median bpc per scheme
"""

import argparse
import csv
import gzip
import hashlib
import pathlib
import random
import statistics

import zstandard

try:
    import s1_sixbit
    import s3_dict
    import s5_heatshrink
    import s6_unishox
    import make_c4_modern as c4gen
    from s2_huffman import HuffmanTable
except ImportError as e:
    raise SystemExit(f"ERROR: {e}\nRun this from the experiment directory that contains harness.py.")

K = 5
LENGTHS = [120, 500, 1000, 2000, 3000, 5000, 20000]
MAXN = max(LENGTHS)
# C5: first kept line of each slice. Slice 0 is the published corpus; the
# others sample the trace every 400,000 readings, skipping the training
# region (kept lines 1,000,000 .. ~1,000,450; guarded up to 1,001,000).
C5_STARTS = [0, 400_000, 800_000, 1_200_000, 1_600_000]
C5_TRAIN_LO, C5_TRAIN_HI = 1_000_000, 1_001_000
ORDER = ["S1-6bit", "S2-en", "S2-dom", "S3-zstd", "S3d-dom", "S3d-en",
         "S4-utf8", "S5-hs8", "S5-hs11", "S6-unishox"]


def kept_lines(path: pathlib.Path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="ascii", errors="replace") as f:
        for line in f:
            fields = line.split()
            if len(fields) == 8:
                yield " ".join(fields)


def c5_slices(src: pathlib.Path) -> list[tuple[int, str]]:
    """(start line, stream of >= MAXN + 200 chars) for each slice; also writes PROVENANCE.txt."""
    want = MAXN + 200
    assert len(C5_STARTS) == K and C5_STARTS == sorted(set(C5_STARTS)) and C5_STARTS[0] == 0
    buf = {s: [] for s in C5_STARTS}
    chars = {s: 0 for s in C5_STARTS}
    open_ = set()
    total = 0
    for i, line in enumerate(kept_lines(src)):
        total = i + 1
        if i in buf:
            open_.add(i)
        for s in list(open_):
            buf[s].append(line)
            chars[s] += len(line) + 1
            if chars[s] >= want:
                open_.discard(s)
        if not open_ and all(chars[s] >= want for s in C5_STARTS):
            break
    short = [s for s in C5_STARTS if chars[s] < want]
    if short:
        raise SystemExit(f"ERROR: the input has only {total} kept lines; slices starting at {short} "
                         "could not be filled. Use the complete data.txt.gz (about 2.3 million readings).")
    out, prov = [], []
    for s in C5_STARTS:
        end = s + len(buf[s]) - 1
        if s <= C5_TRAIN_HI and end >= C5_TRAIN_LO:
            raise SystemExit(f"ERROR: slice starting at {s} overlaps the training region")
        out.append((s, "\n".join(buf[s]) + "\n"))
        prov.append(f"slice {C5_STARTS.index(s)}: kept lines {s}..{end} ({len(buf[s])} lines, {chars[s]} chars)")
    for a, b in zip(out, out[1:]):                      # disjoint: each slice ends before the next starts
        assert a[0] + len(buf[a[0]]) <= b[0]
    pathlib.Path("corpus_slices_c5").mkdir(exist_ok=True)
    pathlib.Path("corpus_slices_c5/PROVENANCE.txt").write_text(
        f"source: Intel Berkeley Research Lab data set, file {src.name}\n"
        f"source sha256: {hashlib.sha256(src.read_bytes()).hexdigest()}\n"
        "rule: keep lines with 8 fields, file order, single-space join (as make_c5_intel.py)\n"
        + "\n".join(prov) + "\n"
        f"training split (s2_train_c5.txt): kept lines {C5_TRAIN_LO} onward; no slice overlaps it\n",
        encoding="utf-8")
    return out


def c4_slices() -> list[tuple[int, str]]:
    window = MAXN + 3000
    rng = random.Random(c4gen.SEED)
    stream = c4gen.gen_stream(rng, c4gen.TRAIN_CHARS + K * window)
    test = stream[c4gen.TRAIN_CHARS:]
    assert len(test) >= (K - 1) * window + MAXN
    return [(c4gen.TRAIN_CHARS + k * window, test[k * window:(k + 1) * window]) for k in range(K)]


def schemes_for(c: str) -> dict:
    en = HuffmanTable.train(pathlib.Path("s2_train.txt").read_bytes())
    dom = HuffmanTable.train(pathlib.Path(f"s2_train_{c}.txt").read_bytes())
    zc = zstandard.ZstdCompressor(level=3)
    zd = zstandard.ZstdDecompressor()
    d3 = s3_dict.codecs_for(c, s3_dict.build_dicts())
    hs = s5_heatshrink.codecs()
    ux = s6_unishox.UnishoxCodec()
    return {
        "S1-6bit": (lambda t: s1_sixbit.encode(t, mode="drop"), s1_sixbit.decode,
                    lambda t: s1_sixbit.canonicalize(t, "drop")[0]),
        "S2-en": (en.encode, en.decode, lambda t: t),
        "S2-dom": (dom.encode, dom.decode, lambda t: t),
        "S3-zstd": (lambda t: zc.compress(t.encode("utf-8")),
                    lambda b: zd.decompress(b).decode("utf-8"), lambda t: t),
        "S3d-dom": (d3["S3d-dom"].encode, d3["S3d-dom"].decode, lambda t: t),
        "S3d-en": (d3["S3d-en"].encode, d3["S3d-en"].decode, lambda t: t),
        "S4-utf8": (lambda t: t.encode("utf-8"), lambda b: b.decode("utf-8"), lambda t: t),
        "S5-hs8": (hs["S5-hs8"].encode, hs["S5-hs8"].decode, lambda t: t),
        "S5-hs11": (hs["S5-hs11"].encode, hs["S5-hs11"].decode, lambda t: t),
        "S6-unishox": (ux.encode, ux.decode, lambda t: t),
    }


def evaluate(c: str, slices: list[tuple[int, str]]) -> list[dict]:
    schemes = schemes_for(c)
    outdir = pathlib.Path(f"corpus_slices_{c}")
    outdir.mkdir(exist_ok=True)
    rows = []
    for k, (start, stream) in enumerate(slices):
        for n in LENGTHS:
            text = stream[:n]
            assert len(text) == n
            (outdir / f"{c}_{n}_s{k}.txt").write_text(text, encoding="utf-8")
            if k == 0:
                ref = pathlib.Path(f"corpus_{c}/{c}_{n}.txt")
                if ref.exists() and ref.read_text(encoding="utf-8") != text:
                    raise SystemExit(f"ERROR: slice 0 differs from {ref}")
            for name in ORDER:
                enc, dec, canon = schemes[name]
                blob = enc(text)
                ok = dec(blob) == canon(text)
                dropped = s1_sixbit.canonicalize(text, "drop")[1] if name == "S1-6bit" else 0
                rows.append(dict(corpus=c, slice=k, start=start, length=n, scheme=name,
                                 zstandard_version=zstandard.__version__, encoded_bytes=len(blob), bpc=round(8 * len(blob) / n, 3),
                                 s1_dropped=dropped, roundtrip="ok" if ok else "MISMATCH"))
        print(f"{c} slice {k} (start {start}): done")
    with open(f"results_slices_{c}.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    bad = sum(r["roundtrip"] != "ok" for r in rows)
    print(f"wrote results_slices_{c}.csv ({len(rows)} rows, {bad} round-trip mismatches)")
    return rows


def summarize(all_rows: list[dict], out) -> None:
    out.write("Five-slice payload robustness (bits/char); 'beats S2-dom' = slices on which the\n"
              "scheme's encoded size is strictly smaller than S2-dom's (of 5).\n")
    for c in ("c4", "c5"):
        rows = [r for r in all_rows if r["corpus"] == c]
        if not rows:
            continue
        out.write(f"\n== {c} ==\n")
        for n in LENGTHS:
            cell = {(r["scheme"], r["slice"]): r for r in rows if r["length"] == n}
            dom = [cell[("S2-dom", k)]["bpc"] for k in range(K)]
            out.write(f"\n{c} {n}: S2-dom bpc median {statistics.median(dom):.3f} "
                      f"range {min(dom):.3f}-{max(dom):.3f}\n")
            for name in ORDER:
                if name == "S2-dom":
                    continue
                wins = sum(cell[(name, k)]["encoded_bytes"] < cell[("S2-dom", k)]["encoded_bytes"]
                           for k in range(K))
                bpcs = [cell[(name, k)]["bpc"] for k in range(K)]
                out.write(f"  {name:10s} beats S2-dom on {wins}/5  bpc median {statistics.median(bpcs):.3f} "
                          f"range {min(bpcs):.3f}-{max(bpcs):.3f}\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="data.txt.gz", help="Intel Lab data file for C5")
    ap.add_argument("--skip-c5", action="store_true")
    args = ap.parse_args()
    print(f"zstandard {zstandard.__version__} | five-slice payload eval (deterministic)")
    for req in ["s2_train.txt", "s2_train_c4.txt", "corpus_c4/c4_120.txt"]:
        if not pathlib.Path(req).exists():
            raise SystemExit(f"ERROR: missing {req} (run make_c4_modern.py first)")
    rows = evaluate("c4", c4_slices())
    if not args.skip_c5:
        src = pathlib.Path(args.input)
        for req in ["s2_train_c5.txt", "corpus_c5/c5_120.txt"]:
            if not pathlib.Path(req).exists():
                raise SystemExit(f"ERROR: missing {req} (run make_c5_intel.py --input {src} first)")
        if not src.exists():
            raise SystemExit(f"ERROR: {src} not found. Download https://db.csail.mit.edu/labdata/data.txt.gz "
                             "and place it next to this script, or pass --input <path>.")
        rows += evaluate("c5", c5_slices(src))
    with open("summary_slices.txt", "w") as f:
        summarize(rows, f)
    print(open("summary_slices.txt").read())
    return 1 if any(r["roundtrip"] != "ok" for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
