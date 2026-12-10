---
name: script-first-config
description: Turn on script-first mode for this conversation. Data files and bulk work go through scripts that print summaries, and a Read guard blocks reads of data files and large files. Only the user starts it, with /script-first-config.
disable-model-invocation: true
hooks:
  PreToolUse:
    - matcher: "Read"
      hooks:
        - type: command
          command: 'f="$HOME/.claude/skills/script-first-config/read_guard.py"; [ -f "$f" ] || exit 0; exec python3 -I "$f"'
          timeout: 5
---

# Script-first mode

Script-first mode is on for the remaining part of this conversation. The user started it with `/script-first-config`.

Purpose: keep raw data and repeated tool calls out of the context window. Each large file that enters the context costs tokens and makes later answers less accurate. A script reads the data and prints only a summary.

## Start

1. Run this command now: `python3 ~/.claude/skills/script-first-config/env_probe.py`
2. The first line of the output gives `PY`. `PY` is the Python interpreter for this project. Use `PY` for all commands below.
3. Tell the user in one line that script-first mode is on. Give `PY` and the libraries that the probe found.
4. Then continue with the request of the user. If there is no request, stop and wait.

## Rules

1. **Direct tools are the default for code.** Use `Read`, `Grep` and `Edit` to read and change source files. This mode does not limit that work.
2. **Write a script in these cases:**
   - The same operation applies to more than 5 files.
   - The task reads a data file (`.csv`, `.tsv`, `.parquet`, `.jsonl`, `.npy`, `.npz`).
   - The task reads all of a text file that is larger than 50 KB.
   - The answer is a calculated value, such as a count, a statistic or a join.
3. **Data files: run the analyzer first.** Command: `PY ~/.claude/skills/script-first-config/analyze.py PATH [PATH ...]`. It prints shape, schema, dtypes, null and NaN counts, and statistics. It also reads `.json` structure and log files. Use `--help` for the options. If the summary is not sufficient, write a scratch script.
4. **Scratch scripts.** If this session has a scratch directory, write the scripts there. If not, use `/tmp/claude-scratch/`. Run each script as one command: `PY <script path>`. Delete the script when the task is complete. If you use a script a second time, ask the user if you can keep it in the project.
5. **One process.** Put loops in the Python script. Do not start Python in a shell loop, because each start loads the interpreter and the libraries again.
6. **Output.** Print summaries only: shape, schema, counts and the first rows. Keep the output to 50 lines or fewer. With NumPy, set `np.set_printoptions(precision=4, suppress=True, threshold=20)`.
7. **Bulk edits by script.** The script prints the list of changed files. Run `git diff --stat` after the script and examine the result.
8. **Missing libraries.** Do not install packages. Tell the user which package is missing and give the install command. Use the fallback until the user installs it.

## Library choice

Use the libraries that the probe found, in this order of preference.

- **Tables (CSV, TSV, Parquet, JSONL):** `polars` lazy scan (`pl.scan_csv`, `pl.scan_parquet`, `pl.scan_ndjson`), then `duckdb`, then the standard library (`csv` for CSV and TSV, `json` line by line for JSONL). Do not use `np.genfromtxt` or `np.loadtxt`, because they use one thread and are slow. Parquet needs `polars`, `duckdb` or `pyarrow`.
- **Arrays:** vectorized `numpy` with the dtype of the source. Use `float32` only when the data does not fit in memory, and calculate sums and means in `float64`. Use `numba` (`@njit`) for a loop that you cannot vectorize. If the probe prints a `numba` line, obey it. Use `torch` or `jax` only when the probe found a GPU.
- **JSON:** `orjson` or `msgspec` for files larger than 10 MB. The standard `json` module is sufficient for smaller files.
- **`.npy`:** `np.load(path, mmap_mode="r", allow_pickle=False)`.
- **`.npz`:** these archives cannot be memory-mapped. Load one member at a time.
- **Library versions:** before you call a `polars` or `duckdb` function, check its signature in the installed version. These APIs change between versions.

## The Read guard

While this mode is on, a hook examines each `Read` call.

- It blocks `.npy`, `.npz` and `.parquet` files, because `Read` cannot show them.
- It blocks `.csv`, `.tsv` and `.jsonl` files, and files larger than 50 KB, when the call has no `limit` or a `limit` larger than 500.
- It permits images, PDF files and notebooks.
- It permits a `Read` with a `limit` of 500 or less. Use `Grep` first to find the lines, then read that part.

When the guard blocks a call, its message gives the commands to use. Follow that message.

## Lifetime

- The mode stays on until the conversation ends.
- `/clear` and `/resume` stop the `Read` guard. If a `Read` of a `.csv` file with no `limit` is not blocked, the guard is off. Then ask the user to type `/script-first-config` again.
