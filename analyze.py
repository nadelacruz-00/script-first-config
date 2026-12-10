#!/usr/bin/env python3
"""Print a short summary of data files. Raw content stays out of stdout.

Supported: .csv .tsv .parquet .jsonl/.ndjson (tables), .npy .npz (arrays),
.json (structure), other files as text or logs.

Exit codes: 0 = all files summarized, 1 = unexpected error,
2 = missing file, or no installed reader for the format.
"""
import argparse
import collections
import math
import os
import re
import sys
import zipfile

LINE_CAP = 200
JSON_MAX_BYTES = 200 * 1024 * 1024
NPZ_MEMBER_MAX_BYTES = 1024 ** 3
BLOCK_ELEMS = 4_000_000
TABLE_EXT = {".csv": "csv", ".tsv": "tsv", ".tab": "tsv", ".parquet": "parquet",
             ".jsonl": "jsonl", ".ndjson": "jsonl"}
LEVEL_RE = re.compile(rb"\b(TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERR(?:OR)?|CRIT(?:ICAL)?|FATAL)\b")
LEVEL_NAME = {b"WARNING": "WARN", b"ERR": "ERROR", b"CRIT": "CRITICAL"}


class NoReader(Exception):
    """No installed library can read this format."""


def _try_import(name):
    try:
        return __import__(name)
    except Exception:
        return None


def fmt(v):
    if v is None:
        return "-"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        return "nan" if math.isnan(v) else "%.6g" % v
    s = str(v)
    return s if len(s) <= 40 else s[:37] + "..."


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def cut(s):
    s = s.replace("\n", "\\n").replace("\r", "")
    return s if len(s) <= LINE_CAP else s[:LINE_CAP - 3] + "..."


# ---------------------------------------------------------------- tables

def table_report(kind, backend, nrows, cols, head_rows, counts, args, note=None):
    """cols: list of (name, dtype, nulls, min, max, mean). head_rows: list of lists."""
    out = []
    if note:
        out.append("note: " + note)
    out.append("rows: %s  cols: %d" % (fmt(nrows), len(cols)))
    shown = cols
    if args.cols:
        want = [c.strip() for c in args.cols.split(",") if c.strip()]
        shown = [c for c in cols if c[0] in want]
        missing = [w for w in want if w not in {c[0] for c in cols}]
        if missing:
            out.append("note: columns not found: " + ", ".join(missing))
    hidden = 0
    if len(shown) > args.max_cols:
        hidden = len(shown) - args.max_cols
        shown = shown[:args.max_cols]
    if shown:
        w = min(32, max(6, max(len(str(c[0])) for c in shown)))
        d = min(18, max(5, max(len(str(c[1])) for c in shown)))
        out.append("%-*s  %-*s  %8s  %12s  %12s  %12s" % (w, "column", d, "dtype", "nulls", "min", "max", "mean"))
        for name, dtype, nulls, mn, mx, mean in shown:
            out.append("%-*s  %-*s  %8s  %12s  %12s  %12s" % (
                w, str(name)[:w], d, str(dtype)[:d], fmt(nulls), fmt(mn)[:12], fmt(mx)[:12], fmt(mean)[:12]))
    if hidden:
        out.append("... %d more columns not shown (use --cols or --max-cols)" % hidden)
    if counts is not None:
        out.append("count by %s (top %d):" % (args.count_by, len(counts)))
        for val, n in counts:
            out.append("  %10d  %s" % (n, fmt(val)))
    if head_rows:
        names = [c[0] for c in shown]
        out.append("head (%d rows): %s" % (len(head_rows), cut(" | ".join(str(n) for n in names))))
        for row in head_rows:
            out.append("  " + cut(" | ".join(fmt(v) for v in row)))
    return out


def table_polars(path, kind, args):
    import polars as pl
    if kind in ("csv", "tsv"):
        lf = pl.scan_csv(path, separator="\t" if kind == "tsv" else ",")
    elif kind == "parquet":
        lf = pl.scan_parquet(path)
    else:
        lf = pl.scan_ndjson(path)

    def collect(q):
        try:
            return q.collect(engine="streaming")
        except TypeError:
            return q.collect()

    schema = lf.collect_schema()
    names = list(schema.names())
    exprs = [pl.len().alias("__n")]
    for i, name in enumerate(names):
        c = pl.col(name)
        exprs.append(c.null_count().alias("n%d" % i))
        if schema[name].is_numeric():
            exprs += [c.min().alias("a%d" % i), c.max().alias("b%d" % i), c.mean().alias("m%d" % i)]
    row = collect(lf.select(exprs)).row(0, named=True)
    cols = [(name, str(schema[name]), row["n%d" % i], row.get("a%d" % i), row.get("b%d" % i), row.get("m%d" % i))
            for i, name in enumerate(names)]
    sel = _select_names(names, args)
    head = [list(r) for r in collect(lf.select(sel).head(args.head)).rows()] if args.head and sel else []
    counts = None
    if args.count_by:
        _need_col(args.count_by, names)
        df = collect(lf.group_by(args.count_by).agg(pl.len().alias("__n")).sort("__n", descending=True).head(20))
        counts = [(r[0], r[1]) for r in df.rows()]
    return row["__n"], cols, head, counts


def _sql_str(s):
    return "'" + s.replace("'", "''") + "'"


def _sql_id(s):
    return '"' + s.replace('"', '""') + '"'


def table_duckdb(path, kind, args):
    import duckdb
    con = duckdb.connect()
    p = _sql_str(path)
    if kind == "csv":
        src = "read_csv_auto(%s, delim=',')" % p
    elif kind == "tsv":
        src = "read_csv_auto(%s, delim='\t')" % p
    elif kind == "parquet":
        src = "read_parquet(%s)" % p
    else:
        src = "read_json_auto(%s, format='newline_delimited')" % p
    desc = con.execute("DESCRIBE SELECT * FROM %s" % src).fetchall()
    names = [d[0] for d in desc]
    types = [d[1] for d in desc]
    numeric = re.compile(r"^(U?(TINY|SMALL|BIG|HUGE)INT|U?INTEGER|FLOAT|DOUBLE|REAL|DECIMAL)")
    parts = ["count(*)"]
    idx = {}
    for i, (name, typ) in enumerate(zip(names, types)):
        q = _sql_id(name)
        idx[i] = [len(parts)]
        parts.append("count(%s)" % q)
        if numeric.match(typ.upper()):
            idx[i] += [len(parts), len(parts) + 1, len(parts) + 2]
            parts += ["min(%s)" % q, "max(%s)" % q, "avg(%s)" % q]
    row = con.execute("SELECT %s FROM %s" % (", ".join(parts), src)).fetchone()
    nrows = row[0]
    cols = []
    for i, (name, typ) in enumerate(zip(names, types)):
        ix = idx[i]
        nulls = nrows - row[ix[0]]
        if len(ix) == 4:
            cols.append((name, typ, nulls, row[ix[1]], row[ix[2]], row[ix[3]]))
        else:
            cols.append((name, typ, nulls, None, None, None))
    sel = _select_names(names, args)
    head = []
    if args.head and sel:
        head = [list(r) for r in con.execute("SELECT %s FROM %s LIMIT %d" % (
            ", ".join(_sql_id(n) for n in sel), src, args.head)).fetchall()]
    counts = None
    if args.count_by:
        _need_col(args.count_by, names)
        q = _sql_id(args.count_by)
        counts = con.execute("SELECT %s, count(*) AS n FROM %s GROUP BY 1 ORDER BY n DESC LIMIT 20" % (q, src)).fetchall()
        counts = [(r[0], r[1]) for r in counts]
    return nrows, cols, head, counts


def table_pyarrow(path, kind, args):
    """Parquet only. Uses file metadata, so min, max and nulls come from row-group statistics."""
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(path)
    md = pf.metadata
    schema = pf.schema_arrow
    names = list(schema.names)
    cols = []
    for i, name in enumerate(names):
        nulls, mn, mx, ok = 0, None, None, True
        for g in range(md.num_row_groups):
            try:
                st = md.row_group(g).column(i).statistics
            except Exception:
                st = None
            if st is None:
                ok = False
                break
            if st.null_count is not None:
                nulls += st.null_count
            if st.has_min_max and not isinstance(st.min, (bytes, str)):
                mn = st.min if mn is None else min(mn, st.min)
                mx = st.max if mx is None else max(mx, st.max)
        cols.append((name, str(schema.field(name).type), nulls if ok else None, mn if ok else None,
                     mx if ok else None, None))
    sel = _select_names(names, args)
    head = []
    if args.head and sel and md.num_row_groups:
        batch = next(pf.iter_batches(batch_size=args.head, columns=sel), None)
        if batch is not None:
            data = batch.to_pydict()
            head = [[data[n][r] for n in sel] for r in range(batch.num_rows)]
    counts = None
    if args.count_by:
        _need_col(args.count_by, names)
        ctr = collections.Counter()
        for batch in pf.iter_batches(columns=[args.count_by]):
            ctr.update(batch.column(0).to_pylist())
        counts = ctr.most_common(20)
    return md.num_rows, cols, head, counts


class _ColStat:
    __slots__ = ("nulls", "n_int", "n_float", "n_other", "mn", "mx", "total")

    def __init__(self):
        self.nulls = self.n_int = self.n_float = self.n_other = 0
        self.mn = self.mx = None
        self.total = 0.0

    def add(self, v):
        if v is None or v == "":
            self.nulls += 1
            return
        if isinstance(v, bool):
            self.n_other += 1
            return
        if isinstance(v, str):
            try:
                v = int(v)
            except ValueError:
                try:
                    v = float(v)
                except ValueError:
                    self.n_other += 1
                    return
        elif not isinstance(v, (int, float)):
            self.n_other += 1
            return
        if isinstance(v, int):
            self.n_int += 1
        else:
            self.n_float += 1
            if math.isnan(v):
                return
        self.total += v
        if self.mn is None or v < self.mn:
            self.mn = v
        if self.mx is None or v > self.mx:
            self.mx = v

    def row(self, name):
        n_num = self.n_int + self.n_float
        if n_num and not self.n_other:
            dtype = "float" if self.n_float else "int"
            return (name, dtype, self.nulls, self.mn, self.mx, self.total / n_num)
        if not n_num and not self.n_other:
            return (name, "null", self.nulls, None, None, None)
        return (name, "str" if not n_num else "mixed", self.nulls, None, None, None)


def table_stdlib(path, kind, args):
    if kind == "parquet":
        raise NoReader("Parquet needs one of these packages: polars, duckdb, pyarrow")
    stats = collections.OrderedDict()
    head, nrows = [], 0
    ctr = collections.Counter() if args.count_by else None
    if kind in ("csv", "tsv"):
        import csv
        csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
        with open(path, newline="", encoding="utf-8", errors="replace") as fh:
            reader = csv.reader(fh, delimiter="\t" if kind == "tsv" else ",")
            names = next(reader, [])
            for n in names:
                stats[n] = _ColStat()
            cs = list(stats.values())
            ncol = len(cs)
            ci = names.index(args.count_by) if args.count_by in names else None
            for rec in reader:
                nrows += 1
                if len(rec) < ncol:
                    rec = rec + [""] * (ncol - len(rec))
                for i in range(ncol):
                    cs[i].add(rec[i])
                if ci is not None:
                    ctr[rec[ci] if rec[ci] != "" else None] += 1
                if len(head) < args.head:
                    head.append({n: (v if v != "" else None) for n, v in zip(names, rec)})
    else:
        import json
        with open(path, "rb") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                nrows += 1
                rec = json.loads(line)
                if not isinstance(rec, dict):
                    rec = {"value": rec}
                for k, v in rec.items():
                    st = stats.get(k)
                    if st is None:
                        st = stats[k] = _ColStat()
                        st.nulls = nrows - 1
                    st.add(v if not isinstance(v, (dict, list)) else True)
                for k, st in stats.items():
                    if k not in rec:
                        st.nulls += 1
                if ctr is not None and args.count_by in rec:
                    v = rec[args.count_by]
                    ctr[v if not isinstance(v, (dict, list)) else str(v)] += 1
                if len(head) < args.head:
                    head.append(rec)
    names = list(stats)
    if args.count_by:
        _need_col(args.count_by, names)
    cols = [st.row(n) for n, st in stats.items()]
    sel = _select_names(names, args)
    head_rows = [[r.get(n) for n in sel] for r in head]
    return nrows, cols, head_rows, (ctr.most_common(20) if ctr is not None else None)


def _select_names(names, args):
    if args.cols:
        want = [c.strip() for c in args.cols.split(",") if c.strip()]
        names = [n for n in names if n in want]
    return names[:args.max_cols]


def _need_col(col, names):
    if col not in names:
        raise ValueError("--count-by column %r is not in the file" % col)


TABLE_BACKENDS = collections.OrderedDict(
    [("polars", table_polars), ("duckdb", table_duckdb), ("pyarrow", table_pyarrow), ("stdlib", table_stdlib)])


def do_table(path, kind, args):
    order = []
    if args.backend == "auto":
        for name in ("polars", "duckdb"):
            if _try_import(name):
                order.append(name)
        if kind == "parquet" and _try_import("pyarrow"):
            order.append("pyarrow")
        order.append("stdlib")
    else:
        if args.backend != "stdlib" and not _try_import(args.backend):
            raise NoReader("backend %s is not installed" % args.backend)
        order = [args.backend]
    notes, last = [], None
    for name in order:
        try:
            nrows, cols, head, counts = TABLE_BACKENDS[name](path, kind, args)
        except NoReader:
            raise
        except ValueError as exc:
            if "--count-by" in str(exc):
                raise
            last = exc
            notes.append("%s failed (%s: %s)" % (name, type(exc).__name__, cut(str(exc))[:80]))
            continue
        except Exception as exc:
            last = exc
            notes.append("%s failed (%s: %s)" % (name, type(exc).__name__, cut(str(exc))[:80]))
            continue
        return name, table_report(kind, name, nrows, cols, head, counts, args, "; ".join(notes) or None)
    raise last


# ---------------------------------------------------------------- arrays

def _blocks(np, arr):
    """Yield parts of arr with BLOCK_ELEMS elements or fewer, so that a memory-mapped array does not load whole."""
    if arr.size <= BLOCK_ELEMS:
        yield np.asarray(arr)
    elif arr.ndim == 1:
        for start in range(0, arr.shape[0], BLOCK_ELEMS):
            yield np.asarray(arr[start:start + BLOCK_ELEMS])
    else:
        per_row = arr.size // arr.shape[0]
        if per_row > BLOCK_ELEMS:
            for i in range(arr.shape[0]):
                for block in _blocks(np, arr[i]):
                    yield block
        else:
            step = max(1, BLOCK_ELEMS // per_row)
            for start in range(0, arr.shape[0], step):
                yield np.asarray(arr[start:start + step])


def _array_stats(np, arr):
    """Statistics in blocks. Sums use float64."""
    kind = arr.dtype.kind
    if kind not in "biuf":
        return None
    if arr.size == 0:
        return {"empty": True}
    if arr.ndim == 0:
        arr = arr.reshape(1)
    n = nan = inf = 0
    total = totsq = 0.0
    mn = mx = None
    for block in _blocks(np, arr):
        if kind == "f":
            nan += int(np.isnan(block).sum())
            inf += int(np.isinf(block).sum())
            block = block[np.isfinite(block)]
        if block.size == 0:
            continue
        b64 = block.astype(np.float64, copy=False)
        n += b64.size
        total += float(b64.sum())
        totsq += float(np.square(b64).sum())
        bmin, bmax = block.min().item(), block.max().item()
        mn = bmin if mn is None or bmin < mn else mn
        mx = bmax if mx is None or bmax > mx else mx
    res = {"nan": nan, "inf": inf, "min": mn, "max": mx}
    if n:
        mean = total / n
        res["mean"] = mean
        res["std"] = math.sqrt(max(0.0, totsq / n - mean * mean))
    return res


def _array_lines(np, label, shape, dtype, nbytes, arr, head):
    out = ["%sshape=%s dtype=%s size=%s" % (label, tuple(shape), dtype, human(nbytes))]
    if arr is None:
        return out
    st = _array_stats(np, arr)
    if st is None:
        out.append("  stats: not calculated for dtype kind %r" % arr.dtype.kind)
    elif st.get("empty"):
        out.append("  stats: array is empty")
    else:
        out.append("  nan=%d inf=%d min=%s max=%s mean=%s std=%s" % (
            st["nan"], st["inf"], fmt(st["min"]), fmt(st["max"]), fmt(st.get("mean")), fmt(st.get("std"))))
    if head and arr.size:
        with np.printoptions(precision=4, suppress=True, threshold=20):
            first = arr[tuple([0] * (arr.ndim - 1))] if arr.ndim > 1 else arr
            out.append("  first values: " + cut(str(np.asarray(first[:head]) if arr.ndim else arr)))
    return out


def do_npy(path, args):
    np = _try_import("numpy")
    if np is None:
        raise NoReader(".npy needs the package numpy")
    try:
        arr = np.load(path, mmap_mode="r", allow_pickle=False)
    except ValueError as exc:
        return "numpy", ["not loaded: %s" % cut(str(exc)), "note: object arrays need pickle, which this tool does not permit"]
    return "numpy mmap", _array_lines(np, "", arr.shape, arr.dtype, arr.size * arr.dtype.itemsize, arr, args.head)


def _npz_header(np, fh):
    version = np.lib.format.read_magic(fh)
    if version == (1, 0):
        return np.lib.format.read_array_header_1_0(fh)
    if version == (2, 0):
        return np.lib.format.read_array_header_2_0(fh)
    return np.lib.format._read_array_header(fh, version)  # header version 3.0 has no public reader


def do_npz(path, args):
    np = _try_import("numpy")
    if np is None:
        raise NoReader(".npz needs the package numpy")
    out = []
    with zipfile.ZipFile(path) as zf:
        members = [m for m in zf.namelist() if m.endswith(".npy")]
        out.append("members: %d" % len(members))
        with np.load(path, allow_pickle=False) as data:
            for m in members:
                key = m[:-4]
                try:
                    with zf.open(m) as fh:
                        shape, _fortran, dtype = _npz_header(np, fh)
                except Exception as exc:
                    out.append("[%s] header not read (%s)" % (key, type(exc).__name__))
                    continue
                nbytes = int(np.prod(shape, dtype=np.int64)) * dtype.itemsize if shape else dtype.itemsize
                arr = None
                note = None
                if dtype.hasobject:
                    note = "  not loaded: object array needs pickle"
                elif nbytes > NPZ_MEMBER_MAX_BYTES:
                    note = "  not loaded: member is larger than %s" % human(NPZ_MEMBER_MAX_BYTES)
                else:
                    arr = data[key]
                out += _array_lines(np, "[%s] " % key, shape, dtype, nbytes, arr, args.head)
                if note:
                    out.append(note)
                del arr
    return "numpy (one member at a time)", out


# ---------------------------------------------------------------- json

def _json_loader():
    orjson = _try_import("orjson")
    if orjson:
        return "orjson", orjson.loads
    msgspec = _try_import("msgspec")
    if msgspec:
        return "msgspec", msgspec.json.decode
    import json
    return "json", json.loads


def _shape(v, depth, indent, out, budget):
    pad = "  " * indent
    if len(out) >= budget:
        return
    if isinstance(v, dict):
        keys = list(v)
        if depth == 0:
            return
        for k in keys[:20]:
            if len(out) >= budget:
                return
            out.append("%s%s: %s" % (pad, cut(str(k))[:60], _kind(v[k])))
            _shape(v[k], depth - 1, indent + 1, out, budget)
        if len(keys) > 20:
            out.append("%s... %d more keys" % (pad, len(keys) - 20))
    elif isinstance(v, list) and v and depth > 0:
        kinds = collections.Counter(_kind(x).split("(")[0] for x in v[:1000])
        out.append("%sitems: %s" % (pad, ", ".join("%s x%d" % kv for kv in kinds.most_common(4))))
        first = v[0]
        if isinstance(first, (dict, list)):
            out.append("%sfirst item:" % pad)
            _shape(first, depth - 1, indent + 1, out, budget)


def _kind(v):
    if isinstance(v, dict):
        return "object(%d keys)" % len(v)
    if isinstance(v, list):
        return "array(%d)" % len(v)
    if isinstance(v, str):
        return "string(%d)" % len(v)
    if v is None:
        return "null"
    return type(v).__name__


def do_json(path, args):
    size = os.path.getsize(path)
    if size > JSON_MAX_BYTES:
        return "none", ["not parsed: the file is %s, larger than the %s limit" % (human(size), human(JSON_MAX_BYTES)),
                        "note: write a script that reads the file as a stream"]
    name, loads = _json_loader()
    with open(path, "rb") as fh:
        data = loads(fh.read())
    out = ["top level: %s" % _kind(data)]
    _shape(data, 3, 1, out, 50)
    return name, out


# ---------------------------------------------------------------- text

def do_text(path, args):
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        if b"\0" in fh.read(8192):
            return "bytes", ["binary file: no text summary"]
        fh.seek(0)
        n = longest = 0
        levels = collections.Counter()
        head, tail = [], collections.deque(maxlen=args.head)
        for line in fh:
            n += 1
            if len(line) > longest:
                longest = len(line)
            m = LEVEL_RE.search(line[:400])
            if m:
                levels[LEVEL_NAME.get(m.group(1), m.group(1).decode())] += 1
            if len(head) < args.head:
                head.append(line)
            else:
                tail.append((n, line))
    out = ["lines: %d  longest line: %d bytes" % (n, longest)]
    if levels:
        out.append("levels: " + "  ".join("%s=%d" % kv for kv in levels.most_common()))
    dec = lambda b: cut(b.decode("utf-8", "replace").rstrip("\n"))
    if head:
        out.append("first %d lines:" % len(head))
        out += ["  %d: %s" % (i + 1, dec(b)) for i, b in enumerate(head)]
    if tail:
        out.append("last %d lines:" % len(tail))
        out += ["  %d: %s" % (i, dec(b)) for i, b in tail]
    return "text", out


# ---------------------------------------------------------------- main

def analyze(path, args):
    ext = os.path.splitext(path)[1].lower()
    if ext in TABLE_EXT:
        kind = TABLE_EXT[ext]
        backend, lines = do_table(path, kind, args)
    elif ext == ".npy":
        kind = "npy"
        backend, lines = do_npy(path, args)
    elif ext == ".npz":
        kind = "npz"
        backend, lines = do_npz(path, args)
    elif ext == ".json":
        kind = "json"
        backend, lines = do_json(path, args)
    else:
        kind = "text"
        backend, lines = do_text(path, args)
    header = "== %s (%s, %s) backend=%s" % (path, kind, human(os.path.getsize(path)), backend)
    lines = [cut(x) for x in lines]
    limit = max(5, args.max_lines) - 1
    if len(lines) > limit:
        extra = len(lines) - (limit - 1)
        lines = lines[:limit - 1] + ["... %d more lines not shown (use --cols, --head 0 or --max-lines)" % extra]
    return [cut(header)] + lines


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Print a short summary of data files: shape, schema, dtypes, null and NaN counts, statistics.",
        epilog="Exit codes: 0 summarized, 1 unexpected error, 2 missing file or no installed reader.")
    ap.add_argument("paths", nargs="+", metavar="PATH", help="files to examine")
    ap.add_argument("--head", type=int, default=5, metavar="N",
                    help="sample rows, values or lines to print (default 5, 0 for none)")
    ap.add_argument("--cols", metavar="a,b", help="tables: show only these columns")
    ap.add_argument("--max-cols", type=int, default=30, metavar="N", help="tables: columns to show (default 30)")
    ap.add_argument("--count-by", metavar="COL", help="tables: print the 20 most frequent values of COL")
    ap.add_argument("--backend", default="auto", choices=["auto", "polars", "duckdb", "pyarrow", "stdlib"],
                    help="tables: force one reader (default auto: polars, duckdb, then the standard library)")
    ap.add_argument("--max-lines", type=int, default=60, metavar="N", help="output lines for each file (default 60)")
    args = ap.parse_args(argv)
    args.head = max(0, args.head)
    args.max_cols = max(1, args.max_cols)
    code = 0
    for i, path in enumerate(args.paths):
        if not os.path.isfile(path):
            print("analyze: %s: file not found" % path, file=sys.stderr)
            code = max(code, 2)
            continue
        try:
            lines = analyze(path, args)
        except NoReader as exc:
            print("analyze: %s: %s" % (path, exc), file=sys.stderr)
            code = max(code, 2)
            continue
        except Exception as exc:
            print("analyze: %s: %s: %s" % (path, type(exc).__name__, cut(str(exc))), file=sys.stderr)
            code = max(code, 1)
            continue
        if i:
            print()
        print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
