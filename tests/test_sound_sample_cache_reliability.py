"""Corrupt ZIP and deterministic Windows cold-writer/hot-reader regressions."""
from concurrent.futures import CancelledError
from hashlib import sha256
import importlib.util
from pathlib import Path
import struct
import threading
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "sound_cache_base_tests", Path(__file__).with_name("test_sound_sample_cache.py")
)
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)

sample_cache = base.sample_cache
np = base.np


class SoundCacheReliabilityTests(base.SoundSampleCacheTests):
    def corrupt_zip(self, *, compression=None):
        before = self.assets_snapshot()
        expected = self.load()
        target = next(self.cache.glob("*.npz"))
        data = bytearray(target.read_bytes())
        local, central = data.index(b"PK\x03\x04"), data.index(b"PK\x01\x02")
        if compression is not None:
            struct.pack_into("<H", data, local + 8, compression)
            struct.pack_into("<H", data, central + 10, compression)
        else:
            struct.pack_into("<H", data, local + 6,
                             struct.unpack_from("<H", data, local + 6)[0] | 1)
            struct.pack_into("<H", data, central + 8,
                             struct.unpack_from("<H", data, central + 8)[0] | 1)
        target.write_bytes(data)
        self.assertTrue(np.array_equal(self.load(), expected))
        self.assertEqual(before, self.assets_snapshot())

    def test_unsupported_zip_compression_rebuilds_from_source(self):
        self.corrupt_zip(compression=99)

    def test_invalid_deflated_zip_stream_rebuilds_from_source(self):
        self.corrupt_zip(compression=8)

    def test_encrypted_zip_flag_rebuilds_without_decrypting(self):
        self.corrupt_zip()

    def test_cold_writer_overlaps_real_open_warm_reader(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        decoder, outcome = sample_cache.librosa.load, []
        replace, conflicts = sample_cache.os.replace, []
        before = self.assets_snapshot()

        def publish(*args):
            try:
                return replace(*args)
            except OSError as error:
                conflicts.append(getattr(error, "winerror", None))
                raise

        def delayed_decoder(*args, **kwargs):
            if threading.current_thread().name == "sound-cache-cold-writer":
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("test decoder gate")
            return decoder(*args, **kwargs)

        def writer():
            try:
                outcome.append(self.load())
            except Exception as error:
                outcome.append(error)
            finally:
                finished.set()

        with patch.object(sample_cache.librosa, "load", side_effect=delayed_decoder), \
                patch.object(sample_cache.os, "replace", side_effect=publish):
            thread = threading.Thread(target=writer, name="sound-cache-cold-writer")
            thread.start()
            try:
                self.assertTrue(entered.wait(10))
                expected = self.load()
                with np.load(next(self.cache.glob("*.npz")), allow_pickle=False) as reader:
                    self.assertTrue(np.array_equal(reader["waveform"], expected))
                    release.set()
                    self.assertTrue(finished.wait(10))
            finally:
                release.set()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        self.assertTrue(np.array_equal(outcome[0], expected))
        if base.os.name == "nt":
            self.assertTrue(set(conflicts) & {5, 32, 33}, "exercise actual sharing denial")
        self.assertFalse(list(self.cache.glob(".sound-sample-*")))
        self.assertEqual(before, self.assets_snapshot())

    @staticmethod
    def sharing_error():
        error = PermissionError("simulated Windows sharing failure")
        error.winerror = 5
        return error

    def miss_first_read(self):
        original, count = sample_cache._read_cache, 0

        def read(path, identity):
            nonlocal count
            count += 1
            return None if count == 1 else original(path, identity)

        return patch.object(sample_cache, "_read_cache", side_effect=read)

    def test_sharing_failure_without_valid_destination_still_raises(self):
        error = self.sharing_error()
        with patch.object(sample_cache.os, "replace", side_effect=error):
            with self.assertRaises(PermissionError) as caught:
                self.load()
        self.assertIs(caught.exception, error)
        self.assertFalse(list(self.cache.glob("*")))

    def test_sharing_fallback_requires_exact_computed_waveform(self):
        expected = self.load()
        target = next(self.cache.glob("*.npz"))
        different = expected + 1
        np.savez(target, waveform=different, identity=target.stem,
                 waveformSha256=sha256(different.tobytes()).hexdigest())
        error = self.sharing_error()
        with self.miss_first_read(), patch.object(sample_cache.os, "replace", side_effect=error):
            with self.assertRaises(PermissionError) as caught:
                self.load()
        self.assertIs(caught.exception, error)
        self.assertFalse(list(self.cache.glob(".sound-sample-*")))

    def test_cancellation_wins_over_valid_sharing_fallback(self):
        self.load()
        stopped = False

        def fail_replace(*args):
            nonlocal stopped
            stopped = True
            raise self.sharing_error()

        def check():
            if stopped:
                raise CancelledError("stopped during publication")

        with self.miss_first_read(), patch.object(sample_cache.os, "replace", side_effect=fail_replace):
            with self.assertRaises(CancelledError):
                self.load(check_stopped=check)
        self.assertFalse(list(self.cache.glob(".sound-sample-*")))

    def test_real_decoder_runtime_error_is_not_cache_corruption(self):
        error = RuntimeError("source decoder failure")
        with patch.object(sample_cache.librosa, "load", side_effect=error):
            with self.assertRaises(RuntimeError) as caught:
                self.load()
        self.assertIs(caught.exception, error)

    def test_object_array_never_enables_pickle(self):
        expected = self.load()
        target = next(self.cache.glob("*.npz"))
        np.savez(target, waveform=np.array(["not-waveform"], dtype=object),
                 identity=target.stem, waveformSha256="0" * 64)
        with patch.object(sample_cache.np, "load", wraps=np.load) as loader:
            actual = self.load()
        self.assertTrue(all(call.kwargs.get("allow_pickle") is False
                            for call in loader.call_args_list))
        self.assertTrue(np.array_equal(actual, expected))

    def test_wrong_dtype_shape_and_nonfinite_rebuild(self):
        expected = self.load()
        target = next(self.cache.glob("*.npz"))
        for value in (expected.astype("float32"), expected.reshape((1, -1)),
                      np.array([float("nan")])):
            np.savez(target, waveform=value, identity=target.stem,
                     waveformSha256=sha256(value.tobytes()).hexdigest())
            self.assertTrue(np.array_equal(self.load(), expected))

    def test_source_change_during_decode_keeps_identity_on_read_bytes(self):
        decoder, before = sample_cache.librosa.load, self.source.read_bytes()

        def replace_source(source, **kwargs):
            self.write_wave(2300)
            return decoder(source, **kwargs)

        with patch.object(sample_cache.librosa, "load", side_effect=replace_source):
            first = self.load()
        identity = sample_cache._identity(before, 48000, self.b, self.a)
        self.assertTrue((self.cache / (identity + ".npz")).exists())
        self.assertFalse(np.array_equal(first, self.load()))
