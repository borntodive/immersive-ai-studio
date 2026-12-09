"""Structurally protected JSON-lines channel.

At startup the real stdin/stdout are duplicated to private, non-inheritable file
descriptors owned by the protocol reader and writer. Then fd 1 is pointed at
stderr and fd 0 at /dev/null, and ``sys.stdout`` is rebound to stderr. From that
moment ``print()`` anywhere in the process, C extensions writing to fd 1 and every
child process (ffmpeg, ``say``, Blender, uv, ...) write to stderr, and no child
can read protocol requests from stdin. Only :class:`Channel` writes to the data
channel: one whole JSON object per line, under a lock, flushed.
"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
from typing import Any, BinaryIO


class Channel:
    def __init__(self, reader: BinaryIO, writer: BinaryIO):
        self._reader = reader
        self._writer = writer
        self._lock = threading.Lock()
        self.closed = False

    @classmethod
    def protect_stdio(cls) -> "Channel":
        """Take over fd 0/1 for the protocol and neutralise them for everything else."""
        for stream in (sys.stdout, sys.__stdout__):
            try:
                if stream is not None:
                    stream.flush()
            except (OSError, ValueError):
                pass
        data_out = os.dup(1)  # os.dup returns a non-inheritable fd: children never see it
        data_in = os.dup(0)
        os.dup2(2, 1)  # fd 1 -> stderr (inherited by every child process)
        devnull = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull, 0)  # children must never consume protocol requests
        os.close(devnull)
        sys.stdout = sys.stderr
        sys.stdin = io.TextIOWrapper(io.BufferedReader(io.FileIO(0, "rb", closefd=False)))
        return cls(os.fdopen(data_in, "rb"), os.fdopen(data_out, "wb"))

    # ------------------------------------------------------------------ io
    def read_line(self) -> bytes | None:
        """Next raw request line, or None on EOF."""
        line = self._reader.readline()
        return line if line else None

    def send(self, obj: dict[str, Any]) -> bool:
        data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode("utf-8")
        with self._lock:
            if self.closed:
                return False
            try:
                self._writer.write(data)
                self._writer.flush()
                return True
            except (BrokenPipeError, OSError, ValueError):
                self.closed = True
                return False

    def close(self) -> None:
        with self._lock:
            self.closed = True
            try:
                self._writer.close()
            except OSError:
                pass
