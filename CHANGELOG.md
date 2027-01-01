# Changelog

## v0.2.0

### Added

- Built-in `tlog sweep` auto-archiver supporting `--harness antigravity|codex|claude|dir`, safe default `--dry-run`, `--min-age-hours` active-file guard, idempotent up-to-date skip, mandatory byte-exact `verify` + `inspect` before `--prune-source`, and pre-delete `lstat` TOCTOU verification.
- Automated 3-OS GitHub Actions CI (`ci.yml`) and tag-triggered release workflow (`release.yml`) building and publishing `tlog-linux-x86_64`, `tlog-macos-arm64`, `tlog-windows-x86_64.exe`, and `SHA256SUMS.txt`.

## v0.1.0

Initial public release of `tlog`, a single-file, byte-exact lossless archive and fast-query format for AI agent JSONL transcripts written in Blood `0.0.28` with vendored `libzstd 1.5.7`.

### Added

- `.tlog` v3 container format with CRC32C-protected 96-byte header, 44-byte footer, 42-byte-per-block metadata index, optional `LinePool` (`solid` default, `paged` opt-in), and adaptive power-of-2 FTS v3 Bloom filter (`256 B .. 64 KiB`).
- Generic JSONL string-value `LinePool` pooling and missing-trailing-newline preservation (`FLAG_FULL_NO_TRAILING_NL`, `FLAG_COMPACT_NO_TRAILING_NL`).
- Base64 and high-entropy blob filtering in FTS tokenization so inline images and encrypted blobs do not bloat the search index.
- Automatic `LinePool` disable for small low-redundancy inputs (`< 1 MiB` and `< 25%` estimated savings).
- Streaming `verify` comparing decoded chunks directly against expected on-disk files with bounded RAM.
- Bounded zstd decompression via `tlog_zstd_frame_content_size` (`MAX_DECOMPRESS_BYTES = 256 MiB`).
- Crash-safe sibling `.wal` (`TWAL` CRC32C frames) with torn-tail recovery, exclusive OS file lock, atomic archive swap, and transient swap retry for concurrent readers.
- CLI commands: `encode`, `decode`, `append`, `compact`, `query` (including `--raw` and `--json`), `verify`, `inspect` (`--json`), `train-dict`, and `--version`/`-V`, with positional path shortcuts and `-o`/`-k`/`-n` aliases.
- Cross-harness metadata adapter normalizing `--role`, `--type`, and `--tool` queries across Antigravity, Codex CLI, Claude Code, and `batten`.
- Prebuilt single-file release binaries for Windows `x86_64` and macOS `arm64` with SHA-256 checksums.
