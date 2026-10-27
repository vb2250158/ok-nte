"""Pure offline sample loading; never opens a capture device or starts a listener."""

import ast
import io
import logging
import os
import tempfile
import unittest
import wave
from concurrent.futures import CancelledError, ThreadPoolExecutor
from hashlib import sha256
from logging.handlers import BufferingHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import librosa
import numpy as np
from scipy.signal import butter, filtfilt

from src.sound_trigger import sample_cache


class SoundSampleCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="sound-sample-cache-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.assets = self.root / "assets/sounds"
        self.assets.mkdir(parents=True)
        self.source = self.assets / "dodge.wav"
        self.write_wave(1000)
        self.cache = self.root / "cache/sound-samples"
        self.b, self.a = butter(4, 1000, btype="highpass", output="ba", fs=48000)
        self.old_cache = Path(str(self.source) + "_48000_4_1000.npy")
        self.old_cache.write_bytes(b"tracked source blob, never overwrite")

    def write_wave(self, frequency):
        samples = (np.sin(np.arange(4800) * 2 * np.pi * frequency / 48000) * 16000)
        with wave.open(str(self.source), "wb") as target:
            target.setnchannels(1)
            target.setsampwidth(2)
            target.setframerate(48000)
            target.writeframes(samples.astype("<i2").tobytes())

    def load(self, **kwargs):
        arguments = dict(cache_dir=self.cache, sample_rate=48000, numerator=self.b,
                         denominator=self.a, check_stopped=lambda: None)
        return sample_cache.load_filtered_sample(self.source, **{**arguments, **kwargs})

    def assets_snapshot(self):
        return {path.name: path.read_bytes() for path in self.assets.iterdir()}

    def test_cold_and_warm_loads_preserve_source_blobs_and_waveform(self):
        before = self.assets_snapshot()
        with patch.object(sample_cache.librosa, "load", wraps=librosa.load) as decode:
            first, second = self.load(), self.load()
        self.assertEqual(decode.call_count, 1)
        self.assertTrue(np.array_equal(first, second))
        original, _ = librosa.load(str(self.source), sr=48000)
        self.assertTrue(np.array_equal(first, filtfilt(self.b, self.a, original)))
        self.assertEqual(before, self.assets_snapshot())
        self.assertEqual(len(list(self.cache.glob("*.npz"))), 1)

    def test_source_bytes_change_with_same_mtime_invalidates_cache(self):
        first = self.load()
        stamp = self.source.stat().st_mtime_ns
        self.write_wave(2100)
        os.utime(self.source, ns=(stamp, stamp))
        second = self.load()
        self.assertFalse(np.array_equal(first, second))
        self.assertEqual(len(list(self.cache.glob("*.npz"))), 2)

    def test_rate_filter_and_dependency_changes_get_distinct_entries(self):
        self.load()
        self.load(sample_rate=24000)
        b, a = butter(3, 800, btype="highpass", output="ba", fs=48000)
        self.load(numerator=b, denominator=a)
        with patch.object(sample_cache, "version", side_effect=lambda name: "changed-" + name):
            self.load()
        self.assertEqual(len(list(self.cache.glob("*.npz"))), 4)

    def test_corrupt_plain_npy_and_wrong_checksum_cache_are_recomputed(self):
        expected = self.load()
        path = next(self.cache.glob("*.npz"))
        identity = path.stem
        plain = io.BytesIO()
        np.save(plain, expected)
        bad = io.BytesIO()
        np.savez(bad, waveform=expected + 10, identity=identity, waveformSha256="0" * 64)
        for content in (b"truncated", plain.getvalue(), bad.getvalue()):
            path.write_bytes(content)
            with patch.object(sample_cache.librosa, "load", wraps=librosa.load) as decode:
                actual = self.load()
            decode.assert_called_once()
            self.assertTrue(np.array_equal(actual, expected))

    def test_corrupt_cache_warns_once_through_ok_and_warm_hit_is_quiet(self):
        expected = self.load()
        path = next(self.cache.glob("*.npz"))
        path.write_bytes(b"truncated")
        handler = BufferingHandler(capacity=100)
        self.addCleanup(handler.close)
        ok_logger = logging.getLogger("ok")
        with (
            patch.object(ok_logger, "handlers", [handler]),
            patch.object(ok_logger, "level", logging.WARNING),
            patch.object(ok_logger, "disabled", False),
        ):
            actual = self.load()
            self.assertTrue(np.array_equal(actual, expected))
            self.assertEqual(len(handler.buffer), 1)
            self.assertEqual(handler.buffer[0].name, "ok")
            self.assertEqual(handler.buffer[0].levelno, logging.WARNING)
            handler.buffer.clear()
            with patch.object(sample_cache.librosa, "load") as decode:
                cached = self.load()
            decode.assert_not_called()
            self.assertTrue(np.array_equal(cached, expected))
            self.assertEqual(handler.buffer, [])

    def test_missing_source_never_uses_old_cache(self):
        self.load()
        self.source.unlink()
        with self.assertRaises(FileNotFoundError):
            self.load()

    def test_cancel_before_decode_and_after_decode_never_publishes_cache(self):
        for fail_at in (1, 3, 5):
            calls = 0
            def cancel():
                nonlocal calls
                calls += 1
                if calls == fail_at:
                    raise CancelledError("fixture stop")
            with self.assertRaises(CancelledError):
                self.load(check_stopped=cancel)
            self.assertFalse(list(self.cache.glob("*")))

    def test_cancel_on_warm_hit_is_still_observed(self):
        self.load()
        calls = 0
        def cancel():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise CancelledError("fixture stop")
        with self.assertRaises(CancelledError):
            self.load(check_stopped=cancel)

    def test_failed_atomic_publish_leaves_assets_and_no_temporary(self):
        before = self.assets_snapshot()
        with patch.object(sample_cache.os, "replace", side_effect=PermissionError("fixture")):
            with self.assertRaises(PermissionError):
                self.load()
        self.assertEqual(before, self.assets_snapshot())
        self.assertFalse(list(self.cache.glob("*")))

    def test_concurrent_cold_readers_publish_one_complete_valid_entry(self):
        before = self.assets_snapshot()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.load(), range(2)))
        self.assertTrue(np.array_equal(results[0], results[1]))
        self.assertTrue(np.array_equal(self.load(), results[0]))
        self.assertEqual(len(list(self.cache.iterdir())), 1)
        self.assertEqual(before, self.assets_snapshot())

    def test_legacy_listener_routes_cache_without_requiring_new_stop_api(self):
        # Compile the actual integration method without importing capture/COM/UI.
        source = Path(__file__).resolve().parents[1] / "src/sound_trigger/SoundListener.py"
        tree = ast.parse(source.read_text(encoding="utf8"))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
        method = next(node for node in cls.body if isinstance(node, ast.FunctionDef)
                      and node.name == "_load_and_cache")
        namespace = {"load_filtered_sample": sample_cache.load_filtered_sample,
                     "get_path_relative_to_exe": lambda *parts: str(self.root.joinpath(*parts))}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        listener = SimpleNamespace(used_sr=48000, _b=self.b, _a=self.a)
        before = self.assets_snapshot()
        namespace["_load_and_cache"](listener, str(self.source))
        self.assertEqual(before, self.assets_snapshot())
        self.assertTrue(list(self.cache.glob("*.npz")))

    def test_bundled_samples_keep_exact_official_filter_output(self):
        assets = Path(__file__).resolve().parents[1] / "assets/sounds"
        for name in ("dodge.wav", "counter.wav"):
            path = assets / name
            before = {p.name: sha256(p.read_bytes()).hexdigest() for p in assets.glob(name + "*")}
            original, _ = librosa.load(path, sr=48000)
            expected = filtfilt(self.b, self.a, original)
            actual = sample_cache.load_filtered_sample(path, cache_dir=self.cache, sample_rate=48000,
                numerator=self.b, denominator=self.a, check_stopped=lambda: None)
            self.assertTrue(np.array_equal(actual, expected))
            self.assertEqual(before, {p.name: sha256(p.read_bytes()).hexdigest()
                                     for p in assets.glob(name + "*")})


if __name__ == "__main__":
    unittest.main()
