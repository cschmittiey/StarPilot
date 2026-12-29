#!/usr/bin/env python3
"""
Copy logged segments with the FlexRay box's CAN IDs rewritten to FlexRay frame IDs, so they match the car's FlexRay DBC.

Forwarded frames of both tiers become address = frame ID and data = [cycle count] + payload, the layout Cabana's
FlexRay fork uses. Each side gets its own bus so nothing collides with the car's CAN frames: 4 = vehicle side,
5 = ECU side, 6 = injected by the box, 7 = received in bypass. Everything else is copied as is.
"""
import argparse
import multiprocessing
import os
from collections.abc import Iterable
from functools import partial
from pathlib import Path

import zstandard as zstd

from opendbc.car.flexray_box import FWD_TAG_LOG_SINGLE, FWD_TAG_SINGLE, decode_forward_id
from openpilot.cereal import log
from openpilot.tools.lib.logreader import decompress_stream

FIRST_BUS = 4
LOG_NAMES = ('rlog.zst', 'rlog')

CanFrame = tuple[int, bytes, int]


class FrameConverter:
  def __init__(self, box_bus: int):
    self.box_bus = box_bus
    self.segments: dict[int, list[bytes]] = {}

  def _join(self, address: int, dat: bytes) -> bytes | None:
    """Segments arrive back-to-back, each with index << 4 | count in byte 0. Returns the payload once it is complete."""
    index, count = dat[0] >> 4, dat[0] & 0xF
    parts = self.segments.pop(address, [])
    if index == 0:
      parts = []
    if index != len(parts):
      return None
    parts.append(dat[1:])
    if len(parts) < count:
      self.segments[address] = parts
      return None
    payload = b''.join(parts)
    return payload[:len(payload) & ~1]  # FlexRay payloads are whole 16-bit words, so an odd byte is CAN-FD padding

  def convert(self, frames: Iterable[CanFrame]) -> list[CanFrame]:
    out = []
    for address, dat, src in frames:
      fwd = decode_forward_id(address) if src == self.box_bus else None
      if fwd is None:
        out.append((address, dat, src))
        continue
      tag, source, frame_id, cycle = fwd
      payload = dat if tag in (FWD_TAG_SINGLE, FWD_TAG_LOG_SINGLE) else self._join(address, dat) if dat else None
      if payload is not None:
        out.append((frame_id, bytes([cycle]) + payload, FIRST_BUS + source))
    return out


def convert_log(data: bytes, box_bus: int) -> tuple[bytes, int]:
  converter = FrameConverter(box_bus)
  out, converted = [], 0
  for event in log.Event.read_multiple_bytes(data):
    builder = event.as_builder()
    if event.which() == 'can':
      frames = converter.convert((c.address, bytes(c.dat), c.src) for c in event.can)
      can = builder.init('can', len(frames))
      for entry, (address, dat, src) in zip(can, frames, strict=True):
        entry.address, entry.dat, entry.src = address, dat, src
        converted += FIRST_BUS <= src < FIRST_BUS + 4
    out.append(builder.to_bytes())
  return b''.join(out), converted


def convert_segment(segment: Path, out_dir: Path, box_bus: int) -> tuple[str, int]:
  source = next(segment / name for name in LOG_NAMES if (segment / name).exists())
  data = source.read_bytes()
  if source.suffix == '.zst':
    data = decompress_stream(data)
  data, converted = convert_log(data, box_bus)
  destination = out_dir / segment.name
  destination.mkdir(parents=True, exist_ok=True)
  (destination / 'rlog.zst').write_bytes(zstd.compress(data, 3))
  return segment.name, converted


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('log_dir', type=Path, help='folder of <route>--<segment> folders')
  parser.add_argument('out_dir', type=Path)
  parser.add_argument('--route', default='', help='only segments whose name starts with this')
  parser.add_argument('--bus', type=int, default=1, help='panda bus the FlexRay box is on')
  parser.add_argument('-j', '--jobs', type=int, default=min(8, os.cpu_count() or 1))
  args = parser.parse_args()
  if args.out_dir.resolve() == args.log_dir.resolve():
    parser.error('out_dir must differ from log_dir')

  segments = sorted(d for d in args.log_dir.iterdir() if d.name.startswith(args.route) and any((d / name).exists() for name in LOG_NAMES))
  if not segments:
    parser.error(f'no segments with an rlog in {args.log_dir}')
  with multiprocessing.Pool(args.jobs) as pool:
    for name, converted in pool.imap(partial(convert_segment, out_dir=args.out_dir, box_bus=args.bus), segments):
      print(f'{name}: {converted} FlexRay frames')


if __name__ == '__main__':
  main()
