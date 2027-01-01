from __future__ import annotations

import base64
import json
import os
import random
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TLOG_BIN = PROJECT_ROOT / "build" / ("tlog.exe" if os.name == "nt" else "tlog")

FLAG_HAS_LINE_POOL = 8
FLAG_PAGED_LINE_POOL = 64
FLAG_FTS_V3_SKIP = 128
FLAG_RECORD_V3_COMPACT = 256
FTS_BLOOM_MIN_BYTES = 256
ZSTD_DICT_MAGIC = 0xEC30A437


def run_tlog(
    args: list[str],
    *,
    stdin_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    if not TLOG_BIN.is_file():
        raise AssertionError(f"Missing compiled binary at {TLOG_BIN}")
    proc = subprocess.run(
        [str(TLOG_BIN), *args],
        input=stdin_bytes,
        capture_output=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            f"tlog {' '.join(args)} failed (exit={proc.returncode})\n"
            f"STDOUT:\n{proc.stdout.decode('utf-8', errors='replace')}\n"
            f"STDERR:\n{proc.stderr.decode('utf-8', errors='replace')}"
        )
    return proc


def dump_json(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def parse_header_footer(path: Path) -> dict[str, int]:
    data = path.read_bytes()
    flags = struct.unpack_from("<I", data, 8)[0]
    _, idx_off, idx_len, fts_off, fts_len, _ = struct.unpack_from(
        "<8sQQQQI", data, len(data) - 44
    )
    return {
        "size": len(data),
        "flags": flags,
        "idx_off": idx_off,
        "idx_len": idx_len,
        "fts_off": fts_off,
        "fts_len": fts_len,
    }


class TestTlogCli(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tlog_cli_")
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_paired_lossless_edge_cases_and_no_trailing_nl(self) -> None:
        head = "H" * 24
        tail = "T" * 24
        l0 = dump_json({
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2027-01-01T00:00:00Z",
            "content": "hello tiếng Việt",
        })
        l1_full = dump_json({
            "step_index": 1,
            "source": "SYSTEM_SDK",
            "type": "SYSTEM_MESSAGE",
            "status": "DONE",
            "created_at": "2027-01-01T00:00:01Z",
            "content": f"{head}MIDDLE_SECRET{tail}",
        })
        l1_comp = dump_json({
            "step_index": 1,
            "source": "SYSTEM_SDK",
            "type": "SYSTEM_MESSAGE",
            "status": "DONE",
            "created_at": "2027-01-01T00:00:01Z",
            "content": f"{head}\n<truncated 13 bytes>\n{tail}",
            "truncated_fields": ["content"],
        })
        l2_u2028 = (
            b'{"step_index":2,"source":"MODEL","type":"GENERIC","status":"DONE",'
            b'"content":"u2028:\\u2028 u2029:\\u2029 end"}'
        )
        l3_reordered = (
            b'{"step_index":3,"source":"MODEL","type":"PLANNER_RESPONSE",'
            b'"status":"DONE","content":"reordered","tool_calls":[{"args":{"b":2,"a":1},"name":"custom_tool"}]}'
        )
        full_bytes = b"\n".join([l0, l1_full, l2_u2028, l3_reordered]) + b"\n"
        comp_bytes = b"\n".join([l0, l1_comp, l2_u2028, l3_reordered]) + b"\n"

        in_f = self.tmp_dir / "full.jsonl"
        in_c = self.tmp_dir / "comp.jsonl"
        in_f.write_bytes(full_bytes)
        in_c.write_bytes(comp_bytes)
        arch = self.tmp_dir / "paired.tlog"
        out_f = self.tmp_dir / "out_full.jsonl"
        out_c = self.tmp_dir / "out_comp.jsonl"
        only_c = self.tmp_dir / "only_comp.jsonl"

        run_tlog(["encode", "--full", str(in_f), "--compact", str(in_c), "--out", str(arch), "--conv", "pair-01", "--level", "9"])
        run_tlog(["verify", "--in", str(arch), "--full", str(in_f), "--compact", str(in_c)])
        run_tlog(["decode", "--in", str(arch), "--out-full", str(out_f), "--out-compact", str(out_c)])
        self.assertEqual(out_f.read_bytes(), full_bytes)
        self.assertEqual(out_c.read_bytes(), comp_bytes)

        run_tlog(["decode", "--in", str(arch), "--out-compact", str(only_c)])
        self.assertEqual(only_c.read_bytes(), comp_bytes)

        # Missing trailing newline preserved byte-for-byte.
        no_nl = b'{"step_index":0,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE","content":"no_nl"}'
        nn_f = self.tmp_dir / "no_nl.jsonl"
        nn_f.write_bytes(no_nl)
        nn_a = self.tmp_dir / "no_nl.tlog"
        nn_o = self.tmp_dir / "no_nl_out.jsonl"
        run_tlog(["encode", "--full", str(nn_f), "--out", str(nn_a), "--conv", "nonl", "--level", "9"])
        run_tlog(["verify", "--in", str(nn_a), "--full", str(nn_f)])
        run_tlog(["decode", "--in", str(nn_a), "--out-full", str(nn_o)])
        self.assertEqual(nn_o.read_bytes(), no_nl)

    def test_linepool_solid_paged_parity_and_small_auto_disable(self) -> None:
        # Build > 200 KiB of unique pooled lines so paged mode splits into multiple 128 KiB pages.
        blocks = [
            "\n".join(f"pub fn pooled_line_{k}_{i}(x: u64) -> u64 {{ return x + {i}u64; }}" for i in range(60))
            for k in range(60)
        ]
        lines = [
            dump_json({
                "step_index": i,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": f"2027-01-01T00:{i % 60:02d}:00Z",
                "content": f"rec_{i}\n{blocks[i % len(blocks)]}",
            })
            for i in range(240)
        ]
        in_f = self.tmp_dir / "pool.jsonl"
        in_f.write_bytes(b"\n".join(lines) + b"\n")
        arch_s = self.tmp_dir / "solid.tlog"
        arch_p = self.tmp_dir / "paged.tlog"
        arch_np = self.tmp_dir / "nopool.tlog"

        run_tlog(["encode", "--full", str(in_f), "--out", str(arch_np), "--conv", "pool-01", "--level", "9", "--no-pool"])
        run_tlog(["encode", "--full", str(in_f), "--out", str(arch_s), "--conv", "pool-01", "--level", "9", "--pool-mode", "solid"])
        run_tlog(["encode", "--full", str(in_f), "--out", str(arch_p), "--conv", "pool-01", "--level", "9", "--pool-mode", "paged"])

        ms = parse_header_footer(arch_s)
        mp = parse_header_footer(arch_p)
        self.assertTrue(ms["flags"] & FLAG_HAS_LINE_POOL)
        self.assertTrue(ms["flags"] & FLAG_RECORD_V3_COMPACT)
        self.assertTrue(mp["flags"] & FLAG_PAGED_LINE_POOL)
        self.assertLess(ms["size"], arch_np.stat().st_size)

        run_tlog(["verify", "--in", str(arch_s), "--full", str(in_f)])
        run_tlog(["verify", "--in", str(arch_p), "--full", str(in_f)])

        qs = json.loads(run_tlog(["query", "--in", str(arch_s), "--lines", "0..9", "--limit", "10", "--json"]).stdout)
        qp = json.loads(run_tlog(["query", "--in", str(arch_p), "--lines", "0..9", "--limit", "10", "--json"]).stdout)
        self.assertEqual(qs["matches"], qp["matches"])
        self.assertLess(qp["telemetry"]["bytes_decompressed"], qs["telemetry"]["bytes_decompressed"])

        # Small low-redundancy input (< 1 MiB, negligible repetition) disables LinePool.
        rng = random.Random(7)
        alpha = "abcdefghijklmnopqrstuvwxyz0123456789 "
        small_lines = []
        for i in range(60):
            body = "".join(rng.choice(alpha) for _ in range(2500))
            if i in (1, 2):
                body = "tiny_dup_line_0123456789abcdef\n" + body
            small_lines.append(dump_json({"step_index": i, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": body}))
        small_f = self.tmp_dir / "small.jsonl"
        small_f.write_bytes(b"\n".join(small_lines) + b"\n")
        small_a = self.tmp_dir / "small.tlog"
        run_tlog(["encode", "--full", str(small_f), "--out", str(small_a), "--conv", "small-u", "--level", "9"])
        self.assertFalse(parse_header_footer(small_a)["flags"] & FLAG_HAS_LINE_POOL)
        run_tlog(["verify", "--in", str(small_a), "--full", str(small_f)])

    def test_train_dict_and_encode_with_dict(self) -> None:
        train_dir = self.tmp_dir / "train"
        train_dir.mkdir()
        samples = [
            dump_json({
                "step_index": i,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": f"2027-01-01T00:00:{i % 60:02d}Z",
                "content": f"shared dictionary training sentence alpha beta gamma {i} " * 3,
            })
            for i in range(120)
        ]
        src = train_dir / "sample.jsonl"
        src.write_bytes(b"\n".join(samples) + b"\n")
        zdict = self.tmp_dir / "corpus.zdict"
        run_tlog(["train-dict", "--in", str(train_dir), "--out", str(zdict), "--size", "32768"])
        self.assertEqual(struct.unpack_from("<I", zdict.read_bytes(), 0)[0], ZSTD_DICT_MAGIC)

        arch = self.tmp_dir / "dict.tlog"
        run_tlog(["encode", "--full", str(src), "--out", str(arch), "--dict", str(zdict), "--level", "9"])
        run_tlog(["verify", "--in", str(arch), "--full", str(src), "--dict", str(zdict)])

    def test_wal_append_modes_sparse_compact_and_torn_tail_recovery(self) -> None:
        s0 = dump_json({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "seed0"})
        sf = self.tmp_dir / "sf.jsonl"
        sc = self.tmp_dir / "sc.jsonl"
        sf.write_bytes(s0 + b"\n")
        sc.write_bytes(s0 + b"\n")
        arch = self.tmp_dir / "wal.tlog"
        run_tlog(["encode", "--full", str(sf), "--compact", str(sc), "--out", str(arch), "--conv", "wal-01", "--level", "9"])

        l1 = dump_json({"step_index": 1, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "via_full_line"})
        run_tlog(["append", "--in", str(arch), "--full-line", l1.decode("utf-8")])

        l2 = dump_json({"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "via_full_file"})
        l2_f = self.tmp_dir / "l2.jsonl"
        l2_f.write_bytes(l2)
        run_tlog(["append", "--in", str(arch), "--full-file", str(l2_f)])

        l3 = dump_json({"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "via_stdin"})
        run_tlog(["append", "--in", str(arch), "--stdin"], stdin_bytes=l3 + b"\n")

        l4 = dump_json({"step_index": 4, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "full_4"})
        c4 = dump_json({"step_index": 4, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "comp_4"})
        l4_f = self.tmp_dir / "l4.jsonl"
        c4_f = self.tmp_dir / "c4.jsonl"
        l4_f.write_bytes(l4)
        c4_f.write_bytes(c4)
        run_tlog(["append", "--in", str(arch), "--full-file", str(l4_f), "--compact-file", str(c4_f)])

        # Append torn bytes to WAL tail and ensure query + compact recover cleanly.
        wal_path = Path(f"{arch}.wal")
        with wal_path.open("ab") as wf:
            wf.write(b"TWAL\x01\x00\x00")

        q_merged = json.loads(run_tlog(["query", "--in", str(arch), "--keyword", "via_stdin", "--json"]).stdout)
        self.assertEqual(len(q_merged["matches"]), 1)

        run_tlog(["compact", "--in", str(arch), "--level", "9"])
        out_f = self.tmp_dir / "wal_out_f.jsonl"
        out_c = self.tmp_dir / "wal_out_c.jsonl"
        run_tlog(["decode", "--in", str(arch), "--out-full", str(out_f), "--out-compact", str(out_c)])
        self.assertEqual(out_f.read_bytes(), b"\n".join([s0, l1, l2, l3, l4]) + b"\n")
        self.assertEqual(out_c.read_bytes(), b"\n".join([s0, c4]) + b"\n")

    def test_inspect_valid_and_corrupt_crc_detection(self) -> None:
        repeated = "\n".join(f"inspect pool shared line {i} abcdefghijklmnopqrstuvwxyz" for i in range(40))
        lines = [
            dump_json({"step_index": i, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": repeated})
            for i in range(6)
        ]
        in_f = self.tmp_dir / "insp.jsonl"
        in_f.write_bytes(b"\n".join(lines) + b"\n")
        arch = self.tmp_dir / "insp.tlog"
        run_tlog(["encode", "--full", str(in_f), "--out", str(arch), "--conv", "insp-01", "--level", "9"])
        run_tlog(["append", "--in", str(arch), "--full-line", json.dumps({"step_index": 6, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "wal_ok"})])

        info = json.loads(run_tlog(["inspect", "--in", str(arch), "--json"]).stdout)
        self.assertTrue(info["crc_ok"])
        self.assertEqual(info["conv_id"], "insp-01")
        self.assertEqual(info["total_full_lines"], 6)
        self.assertEqual(info["pool_mode"], "solid")
        self.assertGreaterEqual(info["fts_bloom_bytes"], FTS_BLOOM_MIN_BYTES)
        self.assertTrue(info["wal_exists"])
        self.assertEqual(info["wal_frames"], 1)
        self.assertFalse(info["wal_had_torn_tail"])

        txt = run_tlog(["inspect", "--in", str(arch)]).stdout.decode("utf-8", errors="replace")
        self.assertIn("conv_id: insp-01", txt)
        self.assertIn("crc_ok: true", txt)

        meta = parse_header_footer(arch)
        raw = arch.read_bytes()
        for label, off in (
            ("header", 10),
            ("pool", 96 + 16),
            ("index", meta["idx_off"] + meta["idx_len"] - 2),
            ("bloom", meta["fts_off"] + 8),
            ("footer", len(raw) - 2),
        ):
            mutated = bytearray(raw)
            mutated[off] ^= 0x01
            bad = self.tmp_dir / f"bad_{label}.tlog"
            bad.write_bytes(mutated)
            self.assertNotEqual(
                run_tlog(["inspect", "--in", str(bad), "--json"], check=False).returncode,
                0,
                f"Expected inspect to reject corrupted {label}",
            )

    def test_query_filters_raw_mode_and_mutual_exclusion(self) -> None:
        full_lines = [
            dump_json({
                "step_index": i,
                "source": "MODEL" if i % 2 else "USER_EXPLICIT",
                "type": "PLANNER_RESPONSE" if i % 2 else "USER_INPUT",
                "status": "DONE",
                "content": f"filter_item_{i}",
                **({"tool_calls": [{"name": "read_file", "args": {"Path": f"f{i}.txt"}}]} if i == 3 else {}),
            })
            for i in range(6)
        ]
        comp_lines = [
            dump_json({"step_index": i, "source": "MODEL" if i % 2 else "USER_EXPLICIT", "type": "PLANNER_RESPONSE" if i % 2 else "USER_INPUT", "status": "DONE", "content": f"compact_item_{i}"})
            for i in range(6)
        ]
        in_f = self.tmp_dir / "q_f.jsonl"
        in_c = self.tmp_dir / "q_c.jsonl"
        in_f.write_bytes(b"\n".join(full_lines) + b"\n")
        in_c.write_bytes(b"\n".join(comp_lines) + b"\n")
        arch = self.tmp_dir / "q.tlog"
        run_tlog(["encode", "--full", str(in_f), "--compact", str(in_c), "--out", str(arch), "--conv", "q-01", "--level", "9"])

        raw_out = run_tlog(["query", "--in", str(arch), "--lines", "1..3", "--raw"]).stdout.splitlines()
        self.assertEqual(raw_out, full_lines[1:4])

        q_step = json.loads(run_tlog(["query", "--in", str(arch), "--steps", "3..3", "--role", "MODEL", "--type", "PLANNER_RESPONSE", "--tool", "read_file", "--json"]).stdout)
        self.assertEqual(len(q_step["matches"]), 1)
        self.assertEqual(q_step["matches"][0]["step_index"], 3)

        q_lim = json.loads(run_tlog(["query", "--in", str(arch), "--view", "compact", "--offset", "1", "--limit", "2", "--json"]).stdout)
        self.assertEqual([m["line_index"] for m in q_lim["matches"]], [1, 2])
        self.assertEqual(q_lim["matches"][0]["record"]["content"], "compact_item_1")

        self.assertNotEqual(run_tlog(["query", "--in", str(arch), "--raw", "--json"], check=False).returncode, 0)

    def test_cross_harness_role_type_tool_queries(self) -> None:
        records = [
            {
                "timestamp": "2027-01-01T00:00:00Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "role": "assistant",
                    "name": "exec_command",
                    "call_id": "call_1",
                    "arguments": '{"cmd":"cargo test"}',
                },
            },
            {
                "uuid": "msg-2",
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "claude_xh_needle"},
                        {"type": "tool_use", "name": "Bash", "input": {"command": "pytest"}},
                    ],
                },
            },
            {
                "id": "node-3",
                "threadId": "t-1",
                "kind": "tool_call",
                "payload": {"role": "model", "toolName": "read_file", "path": "src/batten_xh.ts"},
            },
        ]
        in_f = self.tmp_dir / "xh.jsonl"
        in_f.write_bytes(b"\n".join(dump_json(r) for r in records) + b"\n")
        arch = self.tmp_dir / "xh.tlog"
        run_tlog(["encode", "--full", str(in_f), "--out", str(arch), "--conv", "xh-01", "--level", "9"])

        q_codex = json.loads(run_tlog(["query", "--in", str(arch), "--type", "function_call", "--tool", "exec_command", "--json"]).stdout)
        self.assertEqual(len(q_codex["matches"]), 1)
        self.assertEqual(q_codex["matches"][0]["source"], "assistant")

        q_claude = json.loads(run_tlog(["query", "--in", str(arch), "--role", "assistant", "--tool", "Bash", "--keyword", "claude_xh_needle", "--json"]).stdout)
        self.assertEqual(len(q_claude["matches"]), 1)

        q_batten = json.loads(run_tlog(["query", "--in", str(arch), "--role", "model", "--type", "tool_call", "--tool", "read_file", "--keyword", "batten_xh", "--json"]).stdout)
        self.assertEqual(len(q_batten["matches"]), 1)

    def test_base64_blob_filter_shrinks_fts_and_preserves_trailing_keywords(self) -> None:
        rng = random.Random(123)
        lines = []
        for i in range(8):
            blob = base64.b64encode(rng.randbytes(4096)).decode("ascii")
            lines.append(dump_json({
                "timestamp": f"2027-01-01T00:00:0{i}Z",
                "type": "response_item",
                "payload": {
                    "type": "reasoning",
                    "encrypted_content": blob,
                    "summary": f"data:image/png;base64,{blob}",
                    "note": f"after_blob_needle_{i}",
                },
            }))
        in_f = self.tmp_dir / "b64.jsonl"
        in_f.write_bytes(b"\n".join(lines) + b"\n")
        arch = self.tmp_dir / "b64.tlog"
        run_tlog(["encode", "--full", str(in_f), "--out", str(arch), "--conv", "b64-01", "--level", "9"])
        self.assertLess(parse_header_footer(arch)["fts_len"], 8192)
        q = json.loads(run_tlog(["query", "--in", str(arch), "--keyword", "after_blob_needle_5", "--json"]).stdout)
        self.assertEqual(len(q["matches"]), 1)
        run_tlog(["verify", "--in", str(arch), "--full", str(in_f)])

    def test_fts_v3_bloom_rejects_miss_without_reading_body(self) -> None:
        lines = [
            dump_json({
                "step_index": i,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f"alpha_record_{i} common_token_beta shared_payload_text_{i}",
            })
            for i in range(40)
        ]
        in_f = self.tmp_dir / "fts.jsonl"
        in_f.write_bytes(b"\n".join(lines) + b"\n")
        arch = self.tmp_dir / "fts.tlog"
        run_tlog(["encode", "--full", str(in_f), "--out", str(arch), "--conv", "fts-v3", "--level", "9"])

        meta = parse_header_footer(arch)
        self.assertTrue(meta["flags"] & FLAG_FTS_V3_SKIP)
        raw = bytearray(arch.read_bytes())
        bloom_bytes = struct.unpack_from("<I", raw, meta["fts_off"])[0]
        for pos in range(meta["fts_off"] + 8 + bloom_bytes, meta["fts_off"] + meta["fts_len"]):
            raw[pos] ^= 0xAA
        bad = self.tmp_dir / "fts_bad.tlog"
        bad.write_bytes(raw)

        q_miss = json.loads(run_tlog(["query", "--in", str(bad), "--keyword", "zzz_impossible_bloom_miss_987654", "--json"]).stdout)
        self.assertEqual(len(q_miss["matches"]), 0)
        self.assertEqual(q_miss["telemetry"]["blocks_decompressed"], 0)
        self.assertNotEqual(run_tlog(["query", "--in", str(bad), "--keyword", "alpha_record_5", "--json"], check=False).returncode, 0)

    def test_block_steps_over_u16_max_rejected(self) -> None:
        in_f = self.tmp_dir / "bs.jsonl"
        in_f.write_bytes(dump_json({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "hi"}) + b"\n")
        arch = self.tmp_dir / "bs.tlog"
        proc = run_tlog(["encode", "--full", str(in_f), "--out", str(arch), "--block-steps", "70000"], check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("65535", (proc.stdout + proc.stderr).decode("utf-8", errors="replace"))

    def test_version_and_ergonomic_positional_cli(self) -> None:
        for flag in ("--version", "-V", "version"):
            v = run_tlog([flag]).stdout.decode("utf-8").strip()
            self.assertEqual(v, "tlog 0.2.0")

        l0 = dump_json({"step_index": 0, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "ergo_needle_0"})
        l1 = dump_json({"step_index": 1, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "ergo_needle_1"})
        src = self.tmp_dir / "session.jsonl"
        src.write_bytes(l0 + b"\n")
        arch = self.tmp_dir / "session.tlog"

        run_tlog(["encode", str(src)])
        self.assertTrue(arch.is_file())

        info = json.loads(run_tlog(["inspect", str(arch), "--json"]).stdout)
        self.assertTrue(info["crc_ok"])
        run_tlog(["verify", str(arch), str(src)])

        q = run_tlog(["query", str(arch), "-k", "ergo_needle_0", "-n", "1", "--raw"]).stdout.splitlines()
        self.assertEqual(q, [l0])

        run_tlog(["append", str(arch), "--full-line", l1.decode("utf-8")])
        run_tlog(["compact", str(arch)])

        src.unlink()
        run_tlog(["decode", str(arch)])
        self.assertTrue(src.is_file())
        self.assertEqual(src.read_bytes(), l0 + b"\n" + l1 + b"\n")

        # Unknown flags and extra positional args must fail loudly.
        self.assertNotEqual(run_tlog(["inspect", str(arch), "-z"], check=False).returncode, 0)
        self.assertNotEqual(run_tlog(["inspect", str(arch), "extra_arg"], check=False).returncode, 0)

    def test_sweep_dry_run_apply_idempotent_antigravity_and_prune(self) -> None:
        codex_root = self.tmp_dir / "codex_sessions"
        codex_file = codex_root / "2027" / "01" / "01" / "rollout-2027-01-01-00000000-0000-4000-8000-000000000099.jsonl"
        codex_file.parent.mkdir(parents=True)
        codex_data = dump_json({
            "timestamp": "2027-01-01T00:00:00Z",
            "type": "response_item",
            "payload": {"type": "message", "role": "assistant", "text": "sweep_codex_ok"},
        }) + b"\n"
        codex_file.write_bytes(codex_data)

        self.assertNotEqual(run_tlog(["sweep", str(codex_root), "--prune-source"], check=False).returncode, 0)
        self.assertNotEqual(run_tlog(["sweep", str(codex_root), "--dry-run", "--apply"], check=False).returncode, 0)

        active = json.loads(run_tlog(["sweep", str(codex_root), "--min-age-hours", "1", "--json"]).stdout)
        self.assertEqual(active["skipped_active"], 1)
        self.assertEqual(active["archived"], 0)
        self.assertFalse((codex_root / ".tlog-archives").exists())

        dry = json.loads(run_tlog(["sweep", str(codex_root), "--min-age-hours", "0", "--json"]).stdout)
        self.assertEqual(dry["mode"], "dry-run")
        self.assertEqual(dry["eligible"], 1)
        self.assertEqual(dry["archived"], 0)
        self.assertFalse((codex_root / ".tlog-archives").exists())

        applied = json.loads(run_tlog(["sweep", str(codex_root), "--min-age-hours", "0", "--apply", "--json"]).stdout)
        self.assertEqual(applied["archived"], 1)
        self.assertEqual(applied["verified"], 1)
        self.assertEqual(applied["pruned"], 0)
        self.assertEqual(applied["errors"], 0)
        self.assertTrue(codex_file.is_file())
        codex_arch = Path(applied["items"][0]["archive_path"])
        run_tlog(["verify", str(codex_arch), str(codex_file)])

        rerun = json.loads(run_tlog(["sweep", str(codex_root), "--min-age-hours", "0", "--apply", "--json"]).stdout)
        self.assertEqual(rerun["skipped_up_to_date"], 1)
        self.assertEqual(rerun["archived"], 0)

        ag_root = self.tmp_dir / "ag_brain"
        ag_out = self.tmp_dir / "ag_out"
        cid = "00000000-0000-4000-8000-000000000042"
        logs_dir = ag_root / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        ag_full = dump_json({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "ag_full_sweep"}) + b"\n"
        ag_comp = dump_json({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "ag_comp_sweep"}) + b"\n"
        (logs_dir / "transcript_full.jsonl").write_bytes(ag_full)
        (logs_dir / "transcript.jsonl").write_bytes(ag_comp)

        pruned = json.loads(run_tlog([
            "sweep",
            "--harness", "antigravity",
            "--dir", str(ag_root),
            "--out-dir", str(ag_out),
            "--min-age-hours", "0",
            "--apply",
            "--prune-source",
            "--json",
        ]).stdout)
        self.assertEqual(pruned["archived"], 1)
        self.assertEqual(pruned["verified"], 1)
        self.assertEqual(pruned["pruned"], 1)
        self.assertEqual(pruned["errors"], 0)
        self.assertFalse((logs_dir / "transcript_full.jsonl").exists())
        self.assertFalse((logs_dir / "transcript.jsonl").exists())

        ag_arch = ag_out / f"{cid}.tlog"
        dec_f = self.tmp_dir / "ag_dec_full.jsonl"
        dec_c = self.tmp_dir / "ag_dec_comp.jsonl"
        run_tlog(["decode", str(ag_arch), "--out-full", str(dec_f), "--out-compact", str(dec_c)])
        self.assertEqual(dec_f.read_bytes(), ag_full)
        self.assertEqual(dec_c.read_bytes(), ag_comp)


if __name__ == "__main__":
    unittest.main()
