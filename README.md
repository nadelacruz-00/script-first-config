# script-first-config

A Claude Code skill. Type `/script-first-config` in a conversation to turn on **script-first mode** for that conversation only.

In script-first mode, Claude keeps raw data out of the context window. A script reads the data and prints a short summary. Each large file that enters the context costs tokens and makes later answers less accurate.

The skill is **off by default**. It adds no text to a conversation and blocks no tool call until you type the command.

## What you get

| Part | What it does |
|---|---|
| Policy (`SKILL.md`) | Tells Claude when to write a script and which library to use. Direct `Read`, `Grep` and `Edit` stay the default for source code. |
| Read guard (`read_guard.py`) | A `PreToolUse` hook. It blocks a `Read` of a data file or a large file, and tells Claude what to do. |
| Analyzer (`analyze.py`) | Prints shape, schema, dtypes, null and NaN counts, and statistics for data files. |
| Probe (`env_probe.py`) | Finds the Python interpreter of the current project and the installed data libraries. |

## Prerequisites

**Necessary**

- **Claude Code** with skills, and with hooks in skill frontmatter. The skill was made with Claude Code 2.1.341. Older versions are not tested.
- **Linux**. The hook command uses `sh`. macOS could work, but it is not tested. Windows is not supported.
- **`python3` on the `PATH`**. Python 3.12 and 3.14 are tested. The guard and the probe use only the standard library.
- **`git`**, for the install.

**Optional Python packages**

The skill installs nothing. Each package below is optional. The analyzer uses what it finds and uses a fallback for the rest.

| Package | What it enables | Without it |
|---|---|---|
| `numpy` | `.npy` and `.npz` files | The analyzer cannot read these files. |
| `polars` | Tables (CSV, TSV, Parquet, JSONL) on all CPU cores | The analyzer uses `duckdb`, then the standard library. |
| `duckdb` | Tables, as the second choice | The analyzer uses the standard library. |
| `pyarrow` | Parquet, when `polars` and `duckdb` are absent | Parquet needs one of the three. |
| `orjson` or `msgspec` | Faster JSON | The analyzer uses the standard `json` module. |
| `numba` | Fast loops in the scripts that Claude writes | Claude uses vectorized `numpy`. |
| `torch` or `jax` | GPU work in the scripts that Claude writes | The probe reports no GPU. |

Install the packages where your project runs Python. The probe looks for an interpreter in this order: `$VIRTUAL_ENV`, a `.venv` folder in the project, `$CONDA_PREFIX`, then `python3`.

In a project virtual environment (recommended):

```sh
.venv/bin/python -m pip install numpy polars duckdb pyarrow orjson msgspec
# or, with uv:
uv pip install numpy polars duckdb pyarrow orjson msgspec
```

For the system Python, at user level:

```sh
python3 -m pip install --user numpy polars duckdb pyarrow orjson msgspec
```

On Debian and Ubuntu, `pip` refuses this command because the system Python is "externally managed". You can add `--break-system-packages`. This flag turns off the protection of the distribution. With `--user`, the packages go only into your home folder, but they can hide a system package of the same name. A virtual environment does not have this risk.

**Note about `numba` on some ARM CPUs:** `numba` can stop with an LLVM error when it uses the default CPU model. The probe tests this. If the test fails, the probe tells Claude to set `NUMBA_CPU_NAME=generic`.

## Install

```sh
git clone https://github.com/nadelacruz-00/script-first-config ~/.claude/skills/script-first-config
```

- The folder must be exactly `~/.claude/skills/script-first-config`. The hook command has this path. A project-level install (`<project>/.claude/skills/`) does not start the guard.
- Start a new conversation after the install.
- The install does not change `settings.json` or any `CLAUDE.md` file.

Update:

```sh
git -C ~/.claude/skills/script-first-config pull
```

Remove:

```sh
rm -rf ~/.claude/skills/script-first-config
```

## Use

Type `/script-first-config` in a conversation. Claude then does these steps:

1. It runs the probe and tells you which interpreter and libraries it found.
2. It follows the policy for the remaining part of the conversation.
3. The Read guard examines each `Read` call.

`/clear` and `/resume` stop the guard. Type the command again after them.

Only you can start the skill. `disable-model-invocation: true` keeps the skill description out of the context, so Claude cannot start it.

## Check that it works

The scripts are tested from the command line. The activation step was not tested in a live conversation at the time of publication. Do this check after the install:

1. Start a new conversation.
2. Ask Claude to read a small `.csv` file with the `Read` tool. The read must succeed.
3. Type `/script-first-config`.
4. Ask Claude to read the same file again. The guard must block the read.

If step 4 does not block the read, your Claude Code version possibly does not support hooks in skill frontmatter.

## What the Read guard does

| `Read` call | Result |
|---|---|
| `.npy`, `.npz`, `.parquet` | Blocked. `Read` cannot show these binary files. |
| Image, PDF, `.ipynb` notebook | Permitted. |
| Any other file, with `limit` of 500 or less | Permitted. |
| `.csv`, `.tsv`, `.jsonl`, `.ndjson` | Blocked. |
| File larger than 50 KB | Blocked. |
| All other calls | Permitted. |

The rules apply in this order. When the guard blocks a call, its message gives Claude the analyzer command and the partial-read alternative. If the guard itself has an error, it lets the read continue.

## The analyzer

You can also use the analyzer without Claude:

```sh
python3 ~/.claude/skills/script-first-config/analyze.py sales.csv --count-by city
```

```
== sales.csv (csv, 59 B) backend=polars
rows: 4  cols: 3
column  dtype       nulls           min           max          mean
id      Int64           0             1             4           2.5
score   Float64         1          7.25           9.5          8.25
city    String          0             -             -             -
count by city (top 3):
           2  Manila
           1  Cebu
           1  Davao
head (4 rows): id | score | city
  1 | 9.5 | Manila
  2 | - | Cebu
  3 | 7.25 | Manila
  4 | 8 | Davao
```

```sh
python3 ~/.claude/skills/script-first-config/analyze.py weights.npy
```

```
== weights.npy (npy, 176 B) backend=numpy mmap
shape=(3, 4) dtype=float32 size=48 B
  nan=1 inf=0 min=0.0909091 max=1 mean=0.545455 std=0.28748
  first values: [   nan 0.0909 0.1818 0.2727]
```

| File type | How the analyzer reads it |
|---|---|
| `.csv`, `.tsv`, `.parquet`, `.jsonl` | `polars` lazy scan, then `duckdb`, then `pyarrow` (Parquet only), then the standard library |
| `.npy` | Memory-mapped, statistics in blocks |
| `.npz` | Header of each member first, then one member at a time |
| `.json` | Structure to a depth of 3. Files larger than 200 MB are not parsed. |
| Other files | Text or log summary: line count, log levels, first and last lines |

Options: `--head N`, `--cols a,b`, `--max-cols N`, `--count-by COL`, `--backend auto|polars|duckdb|pyarrow|stdlib`, `--max-lines N`. Run the analyzer with `--help` for the details.

Output limits: 60 lines for each file and 200 characters for each line. The analyzer never loads pickled objects (`allow_pickle=False`).

Exit codes: 0 = summarized, 1 = unexpected error, 2 = file not found or no installed reader for the format.

## Limits

- **No permission rules.** The skill adds none. Outside auto mode, Claude asks for approval before it runs a script.
- **Subagents.** The Claude Code documentation does not say that a skill hook also runs in subagents. A subagent could read a file that the guard blocks in the main conversation.
- **Hook input.** The guard reads `tool_input.file_path` and `tool_input.limit`. If a later Claude Code version changes these names, the guard could block small partial reads.
- **User-level install only.** See [Install](#install).

## License

This repository has no license file at this time.
