# tlog

`tlog` is a single-file, byte-exact lossless archive and fast-query format for AI agent JSONL transcripts (Antigravity, Codex CLI, Claude Code, `batten`, and arbitrary JSONL). It is written in **Blood 0.0.28** and statically links vendored **libzstd 1.5.7**.

## Install

Download a single self-contained binary (`~1.5 MiB` macOS `arm64`, `~1.6 MiB` Linux `x86_64`, `~2.0 MiB` Windows `x86_64`, zero runtime dependencies) into your `PATH`:

**macOS (`arm64`):**

```bash
curl -fsSL https://github.com/codepawl/tlog/releases/latest/download/tlog-macos-arm64 -o ~/.local/bin/tlog && chmod +x ~/.local/bin/tlog
```

**Linux (`x86_64`):**

```bash
mkdir -p ~/.local/bin && curl -fsSL https://github.com/codepawl/tlog/releases/latest/download/tlog-linux-x86_64 -o ~/.local/bin/tlog && chmod +x ~/.local/bin/tlog
```

**Windows (`x86_64`, PowerShell):**

```powershell
New-Item -ItemType Directory -Force "$HOME\.local\bin" | Out-Null; irm https://github.com/codepawl/tlog/releases/latest/download/tlog-windows-x86_64.exe -OutFile "$HOME\.local\bin\tlog.exe"
```

## Quickstart

```bash
tlog encode session.jsonl                  # creates session.tlog
tlog inspect session.tlog                  # fast metadata + CRC check
tlog query session.tlog -k "error" --raw | jq .
tlog verify session.tlog session.jsonl
tlog decode session.tlog                   # restores session.jsonl byte-for-byte
```

## Auto-archiving (`tlog sweep`)

`tlog sweep` previews by default (`--dry-run`) and skips files modified within `--min-age-hours` (default `6`). Archives are always verified byte-for-byte (`verify` + `inspect`) before `--prune-source` can remove originals, with a pre-delete `lstat` TOCTOU guard:

```bash
# Preview settled sessions without writing anything
tlog sweep --harness codex --min-age-hours 24
tlog sweep --harness claude --min-age-hours 24
tlog sweep --harness antigravity --min-age-hours 24

# Archive + verify (keeps original .jsonl files)
tlog sweep --harness codex --min-age-hours 24 --apply

# Archive + verify + remove original .jsonl files after matching size/mtime
tlog sweep --harness antigravity --min-age-hours 24 --apply --prune-source

# Arbitrary directory (cron example: daily at 03:00)
# 0 3 * * * ~/.local/bin/tlog sweep --harness codex --min-age-hours 24 --apply >> ~/.tlog-sweep.log 2>&1
```

## Why `.tlog`

AI agent logs balloon because the same tool outputs, source files, and system context repeat across dozens of turns, and paired `full`/`compact` logs duplicate nearly every record. Plain `gzip` or `zstd` compresses well only if you decompress the whole file to read a single turn.

`tlog` separates three concerns:

1. **LinePool deduplication**: repeated code/output lines across a session are hoisted into a single deduplicated pool (`solid` by default for maximum ratio, `paged` opt-in for ultra-low RSS random reads) and reused as a zstd prefix dictionary across blocks. Low-redundancy small inputs (`< 1 MiB` and `< 25%` pool savings) automatically disable `LinePool` to avoid header overhead.
2. **Paired compact record encoding**: Antigravity `full` + `compact` pairs share one payload via exact structural projection; arbitrary JSONL falls back to byte-exact raw JSON with string-value `LinePool` spans and preserves missing trailing newlines.
3. **Skip-friendly indexing and WAL**: every archive embeds a 42-byte-per-block metadata index (CRC32C-protected), an adaptive power-of-2 FTS v3 Bloom filter (`256 B .. 64 KiB`, CRC32C-protected) over front-coded postings with a base64/high-entropy blob filter, and a sibling `.wal` file (`TWAL` CRC32C-framed) guarded by an exclusive OS file lock for safe concurrent appends and atomic compaction.

## On-disk layout

- `TlogHeader` (`96 B`): `TLOG\x01\x00\x00\x00`, flags, `dict_id`, `block_count`, full/compact line counts, `compacted_wal_seq`, `conv_id` (`<= 43 B`), CRC32C.
- Optional `PoolHeader` (`20 B`) + solid zstd pool or paged directory (`8 B + N * 16 B`) + page frames.
- `block_count` compressed data blocks (default `256` lines / `512 KiB` raw cap).
- `BlockMeta` index (`block_count * 42 B` + `4 B` CRC32C when `FLAG_INDEX_HAS_CRC32C`).
- Optional FTS v3 blob (`u32 bloom_bytes`, `u32 bloom_crc32c`, Bloom bitmap, `u64 raw_len`, zstd front-coded postings).
- `TlogFooter` (`44 B`): `TLOGEND\x01`, index/FTS offsets and lengths, CRC32C.

## Durability and safety

- **Bounded decompression**: `tlog_zstd_frame_content_size` validates every frame against `MAX_DECOMPRESS_BYTES = 256 MiB` and the expected raw length before allocation.
- **Full metadata integrity**: header, footer, `BlockMeta` index, `LinePool` header/directory, FTS v3 Bloom bitmap, and every WAL frame carry CRC32C checks.
- **Streaming `verify`**: compares decoded chunks directly against on-disk expected files without loading entire transcripts into RAM or writing temp files.
- **Crash-safe append/compact**: sibling `.wal` tolerates torn tails, exclusive OS lock serializes writers and compactors, atomic temp-rename swaps the archive, and readers retry transient swap errors.

## Benchmarks

Measured on Windows `x86_64` (release build, byte-exact `verify` passed on every row):

| Dataset | Raw | `gzip -6` | `zstd -9` | `tlog L9` | `tlog L19` | Query |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Antigravity `S1` (paired) | 74.32 MiB | 4.80x | 8.15x | **12.92x** (5.75 MiB) | **15.59x** (4.77 MiB) | ~14 ms (`paged`) |
| Codex CLI session 1 | 53.50 MiB | 1.49x | 1.67x | **1.54x** | **1.56x** | 17.5 ms |
| Codex CLI session 2 | 29.17 MiB | 1.45x | 1.64x | **1.52x** | **1.56x** | 16.2 ms |
| Codex CLI session 3 | 25.50 MiB | 2.70x | 3.24x | **3.11x** | **3.21x** | 22.5 ms |
| `batten` nodes (417) | 0.45 MiB | 4.60x | 5.15x | **3.39x** | **3.71x** | 14.0 ms |
| `batten` trace | 0.56 MiB | 5.60x | 6.45x | **3.13x** | **3.58x** | 17.7 ms |
| Claude-style synthetic | 0.62 MiB | 66.33x | 393.20x | **210.39x** | **214.18x** | 18.8 ms |
| 512 MiB scale monster | 512.00 MiB | - | - | **27.77x** (18.44 MiB) | - | 91.6 ms (62.4 MiB RSS) |

Batch 1 highlights:

- Streaming `verify` on the 512 MiB monster (`123,204` lines, `49.55 MiB` `LinePool`, `482` blocks) runs in `1.58 s` at **`66.2 MiB` peak RSS** (down from `1,224 MiB`).
- Base64 / high-entropy FTS filtering recovered **`+0.15x` to `+0.60x`** on real Codex CLI sessions with inline images and `encrypted_content` blobs, beating `gzip -6` across all three sessions while keeping full-text search.
- Small-file `LinePool` auto-gating removed `0.5%` to `2.6%` header overhead on low-redundancy `batten` logs (`0.0%` regression vs `--no-pool`).
- Full durability suite: `7/7` zip-bomb cases rejected at `~2 MiB` RSS, `200/200` fuzz cases with `0` crashes/OOMs, `442/442` concurrent readers + `25/25` appends + `5/5` compacts with `0` failures, `5/5` kill-mid-compact recoveries, and `15/15` Blood tests passing on both Windows `x86_64` and Mac `arm64`.

## CLI usage

```text
tlog <encode|decode|append|compact|query|verify|inspect|sweep|train-dict|--version> [options]

  encode     [full.jsonl] [out.tlog] [--full <path>] [--compact <path>] [-o|--out <archive.tlog>]
             [--conv <id>] [--dict <zdict>] [--block-steps N] [--block-cap BYTES] [--level N]
             [--pool-mode paged|solid] [--no-pool]
  decode     [archive.tlog] [out.jsonl] [--in <archive.tlog>] [-o|--out-full <path>]
             [--out-compact <path>] [--dict <zdict>]
  append     [archive.tlog] [--in <archive.tlog>] (--full-line <json> | --full-file <path> | --stdin)
             [--compact-line <json> | --compact-file <path>] [--durable]
  compact    [archive.tlog] [--in <archive.tlog>] [--dict <zdict>] [--block-steps N]
             [--block-cap BYTES] [--level N] [--pool-mode paged|solid] [--no-pool]
  query      [dir_or_tlog] [--in <dir_or_tlog>] [--conv <id>] [--steps a..b] [--lines a..b]
             [--role r] [--type t] [--tool n] [-k|--keyword s] [--view full|compact]
             [-n|--limit N] [--offset N] [--dict <zdict>] [--json | --raw]
  verify     [archive.tlog] [full.jsonl] [compact.jsonl] [--in <archive.tlog>]
             [--full <path>] [--compact <path>] [--dict <zdict>]
  inspect    [archive.tlog] [--in <archive.tlog>] [--json]
  sweep      [root_dir] [--harness dir|antigravity|codex|claude] [--dir <path>]
             [-o|--out-dir <path>] [--min-age-hours N] [--level N] [--pool-mode paged|solid]
             [--no-pool] [--dry-run | --apply] [--prune-source] [--json]
  train-dict [jsonl_or_dir] [corpus.zdict] [--in <jsonl_or_dir>] [-o|--out <corpus.zdict>] [--size BYTES]
  --version  print tlog version
```

Cross-harness metadata filtering (`--role`, `--type`, `--tool`) works out of the box across Antigravity, Codex CLI (`payload.role`, `payload.type`, `payload.name`), Claude Code (`message.role`, `message.content[].tool_use`), and `batten` (`kind`, `payload.role`, `payload.toolName`).

## Build and test

Requires Blood `0.0.28+` and `clang` (`BLOOD_CC` on Windows).

```bash
blood check package.blood
blood lint package.blood
blood test --release package.blood
blood build tlog.main --release -o build/tlog package.blood
```

On Windows, output `-o build/tlog.exe`.

## License

MIT License. See [LICENSE](LICENSE). Vendored `libzstd 1.5.7` under `vendor/zstd/` is licensed under BSD-3-Clause (`vendor/zstd/LICENSE`).
