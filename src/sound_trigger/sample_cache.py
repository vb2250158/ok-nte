"""Derived sound samples live in the application's writable cache, never assets."""

import hashlib
import io
import json
import os
import tempfile
from importlib.metadata import version
from lzma import LZMAError
from pathlib import Path
from zipfile import BadZipFile
from zlib import error as ZlibError

import librosa
import numpy as np
from ok import Logger
from scipy.signal import filtfilt

logger = Logger.get_logger(__name__)


def _identity(source, sample_rate, numerator, denominator):
    metadata = {
        "pipeline": "librosa-default-mono-filtfilt@1",
        "sourceSha256": hashlib.sha256(source).hexdigest(),
        "sampleRate": sample_rate,
        "numerator": np.asarray(numerator).tolist(),
        "denominator": np.asarray(denominator).tolist(),
        "dependencies": {
            name: version(name) for name in ("numpy", "scipy", "librosa", "soundfile", "soxr")
        },
    }
    return hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()


def _waveform_hash(waveform):
    return hashlib.sha256(waveform.tobytes()).hexdigest()


def _read_cache(path, identity):
    try:
        archive = np.load(path, allow_pickle=False)
        if not isinstance(archive, np.lib.npyio.NpzFile):
            return None
        with archive as cached:
            if set(cached.files) != {"waveform", "identity", "waveformSha256"}:
                return None
            waveform = cached["waveform"]
            if (
                waveform.ndim != 1
                or waveform.dtype != np.dtype("float64")
                or not waveform.size
                or not np.isfinite(waveform).all()
                or cached["identity"].item() != identity
                or cached["waveformSha256"].item() != _waveform_hash(waveform)
            ):
                return None
            return waveform
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, EOFError, BadZipFile, RuntimeError,
            ZlibError, LZMAError):
        logger.warning("Ignoring an invalid derived sound sample cache")
        return None


def load_filtered_sample(
    path, *, cache_dir, sample_rate, numerator, denominator, check_stopped=None
):
    # The bound legacy listener has synchronous initialization and no stop
    # callback. Callers that have a cancellation owner can supply its check.
    if check_stopped is None:
        check_stopped = lambda: None
    check_stopped()
    # The digest and decoder consume identical bytes, even if the source changes
    # while decoding. Source errors remain errors; there is no stale fallback.
    source = Path(path).read_bytes()
    identity = _identity(source, sample_rate, numerator, denominator)
    destination = Path(cache_dir) / (identity + ".npz")
    cached = _read_cache(destination, identity)
    check_stopped()
    if cached is not None:
        return cached

    waveform, _ = librosa.load(io.BytesIO(source), sr=sample_rate)
    check_stopped()
    waveform = filtfilt(numerator, denominator, waveform)
    check_stopped()
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".sound-sample-", dir=destination.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            np.savez(
                stream,
                waveform=waveform,
                identity=identity,
                waveformSha256=_waveform_hash(waveform),
            )
            stream.flush()
            os.fsync(stream.fileno())
        check_stopped()
        # Concurrent cold loads produce the same identity; readers see one
        # complete archive. A failed write never falls back to an assets path.
        try:
            os.replace(temporary, destination)
        except OSError as error:
            # A Windows reader can deny replacement after another cold loader
            # publishes. One validated read suffices; do not retry or suppress
            # a real storage failure, a different waveform, or cancellation.
            if getattr(error, "winerror", None) not in {5, 32, 33}:
                raise
            check_stopped()
            existing = _read_cache(destination, identity)
            check_stopped()
            if existing is None or not np.array_equal(existing, waveform):
                raise
            return existing
    finally:
        Path(temporary).unlink(missing_ok=True)
    return waveform
