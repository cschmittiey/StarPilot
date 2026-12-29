import pytest

from opendbc.car import flexray_box as fb
from openpilot.cereal import log
from tools.car_porting.flexray_box_rlog import FrameConverter, convert_log

BUS = 1
PAYLOAD = bytes(range(32))


def segments(payload, padding=0):
  parts = [payload[i:i + 63] for i in range(0, len(payload), 63)]
  parts[-1] += bytes(padding)
  return [bytes([i << 4 | len(parts)]) + part for i, part in enumerate(parts)]


@pytest.mark.parametrize('tag', (fb.FWD_TAG_SINGLE, fb.FWD_TAG_LOG_SINGLE))
@pytest.mark.parametrize('source', range(4))
def test_forwarded_frame_gets_its_frame_id_side_and_cycle(tag, source):
  assert FrameConverter(BUS).convert([(fb.forward_id(source, 36, 63, tag), PAYLOAD, BUS)]) == [(36, bytes([63]) + PAYLOAD, 4 + source)]


def test_other_frames_are_untouched():
  frames = [(0x58, bytes(8), 0), (fb.CANID_HEARTBEAT, fb.build_heartbeat(), BUS), (10, PAYLOAD, 128 + BUS), (fb.forward_id(0, 10, 0), PAYLOAD, 0)]
  assert FrameConverter(BUS).convert(frames) == frames


@pytest.mark.parametrize('tag', (fb.FWD_TAG_SEGMENTED, fb.FWD_TAG_LOG_SEGMENTED))
@pytest.mark.parametrize('size, padding', ((100, 10), (180, 9), (126, 0)))
def test_segments_are_joined_across_events(tag, size, padding):
  converter, payload = FrameConverter(BUS), bytes(range(size))
  address = fb.forward_id(fb.SRC_ECU, 40, 3, tag)
  out = [frame for part in segments(payload, padding) for frame in converter.convert([(address, part, BUS)])]
  assert len(out) == 1
  frame_id, dat, src = out[0]
  assert (frame_id, src, dat[0]) == (40, 5, 3)
  assert dat[1:1 + size] == payload and not any(dat[1 + size:]) and len(dat) % 2 == 1


def test_cut_short_segments_are_dropped():
  converter, payload = FrameConverter(BUS), bytes(range(100))
  address = fb.forward_id(fb.SRC_ECU, 40, 3, fb.FWD_TAG_LOG_SEGMENTED)
  first, second = segments(payload)
  assert converter.convert([(address, second, BUS), (address, first, BUS)]) == []
  assert converter.convert([(address, part, BUS) for part in (first, second)]) == [(40, bytes([3]) + payload, 5)]


def test_convert_log_only_changes_can_events():
  can = log.Event.new_message(logMonoTime=5, valid=True)
  entry = can.init('can', 1)[0]
  entry.address, entry.dat, entry.src = fb.forward_id(fb.SRC_VEHICLE, 10, 4, fb.FWD_TAG_LOG_SINGLE), PAYLOAD, BUS
  sendcan = log.Event.new_message(logMonoTime=6)
  entry = sendcan.init('sendcan', 1)[0]
  entry.address, entry.dat, entry.src = 10, PAYLOAD, BUS

  data, converted = convert_log(can.to_bytes() + sendcan.to_bytes(), BUS)
  assert converted == 1
  out = list(log.Event.read_multiple_bytes(data))
  assert (out[0].logMonoTime, out[0].valid) == (5, True)
  assert [(c.address, c.dat, c.src) for c in out[0].can] == [(10, bytes([4]) + PAYLOAD, 4)]
  assert out[1].as_builder().to_bytes() == sendcan.to_bytes()
