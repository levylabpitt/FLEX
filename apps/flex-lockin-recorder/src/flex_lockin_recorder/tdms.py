"""Numbered TDMS files in the layout of the LabVIEW Transport VIs, written in blocks."""

from __future__ import annotations

import io
import os
from collections.abc import Mapping
from pathlib import Path

import numpy as np
from nptdms import ChannelObject, RootObject, TdmsFile, TdmsWriter

GROUP = "Data.000000"


class DataFile:
    """``<folder>/<name>.<number>.tdms``, with the next free number.

    The file is only open while a block is written. A block that fails is cut off again,
    so the file stays readable and the same block can be retried.
    """

    def __init__(self, folder: str | Path, name: str, properties: Mapping[str, str] | None = None):
        self.folder = Path(folder)
        self.name = name
        self.path: Path | None = None
        self._properties = dict(properties or {})
        self._size = 0

    def append(self, channels: Mapping[str, np.ndarray], properties: Mapping[str, str] | None = None) -> None:
        self._properties.update(properties or {})
        if self.path is None:
            self.path = self._create()
        block = self._block(channels)
        with open(self.path, "r+b") as file:
            file.truncate(self._size)
            file.seek(self._size)
            file.write(block)
            file.flush()
            os.fsync(file.fileno())
        self._size += len(block)
        self._properties.clear()

    def _create(self) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        numbers = [p.name[len(self.name) + 1:-len(".tdms")] for p in self.folder.iterdir()
                   if p.name.startswith(self.name + ".") and p.suffix == ".tdms"]
        number = max((int(n) for n in numbers if n.isdigit()), default=-1) + 1
        while True:
            path = self.folder / f"{self.name}.{number:06d}.tdms"
            try:
                path.open("xb").close()
            except FileExistsError:
                number += 1
                continue
            self._properties["name"] = path.stem
            return path

    def _block(self, channels: Mapping[str, np.ndarray]) -> bytes:
        buffer = io.BytesIO()
        with TdmsWriter(buffer) as writer:
            writer.write_segment(
                [RootObject(properties=self._properties),
                 *(ChannelObject(GROUP, name, _channel(values)) for name, values in channels.items())])
            return buffer.getvalue()


def _channel(values) -> np.ndarray:
    values = np.atleast_1d(np.asarray(values))
    return values if values.dtype.kind == "U" else values.astype(float)


def load(path: str | Path) -> dict[str, np.ndarray]:
    """The columns of a recording or a sweep, by name."""
    return {channel.name: channel[:] for channel in TdmsFile.read(path)[GROUP].channels()}
