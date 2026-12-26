"""openpilot resumes steering cleanly after card or controlsd stops running for a moment"""
from collections import Counter

import pytest
from opendbc.car import structs
from opendbc.car.volvo.carstate import MAX_WAITING_FRAMES
from opendbc.car.volvo.tests.test_cma import CMA, REPLACED, STOCK_BUS, packet
from opendbc.car.volvo.tests.test_cma_lca_5_resync import LCA_5, Drive, _lca_5_angle

TARGET = 3.  # deg
FREEZES = (2, 3, 4, 5, 6, 7, 10, 50)  # 10 ms cycles missed, on both sides of panda's 50 ms LCA_5 timeout


def _lca_5_counters(msgs):
  return [data[3] >> 4 for address, data, _ in msgs if address == LCA_5]


class FreezeDrive(Drive):
  def _incoming(self):
    msgs = [m for m in super()._incoming() if m[0] != LCA_5]
    if self.frame % 2 == 0:
      msgs.append(self.mid.make_can_msg('LCA_5', 0, {'COUNTER': (self.frame * 2) % 15}))
    return msgs

  def freeze(self, cycles, *, card=True, wheel_change=0., late_wheel_change=0.):
    """Miss `cycles` cycles, then run one. card: CAN also queues up unread, as when card freezes instead of controlsd.
    late_wheel_change: the wheel moves after openpilot read it but before panda checks the command.
    Returns the stock frames read by the cycle that runs and what it sent."""
    pending = []
    for cycle in range(cycles + 1):
      now = 1_000_000_000 + self.frame * 10_000_000
      self.wheel += wheel_change / (cycles + 1)
      incoming = self._incoming()
      self.lib.set_timer(self.frame * 10_000)
      for msg in incoming:
        assert self.lib.safety_rx_hook(packet(msg))
      self.lib.safety_tick()
      self.lib.set_controls_allowed(True)
      pending.append((now, incoming))
      if not card or cycle == cycles:
        self.ci.update(pending)
        given = [m for _, msgs in pending for m in msgs if STOCK_BUS.get(m[0]) == m[2]]
        pending = []
      self.frame += 1

    cc = structs.CarControl.new_message()
    cc.latActive = True
    cc.actuators.steeringAngleDeg = TARGET
    _, sent = self.ci.apply(cc.as_reader(), now)
    self.wheel += late_wheel_change
    assert self.lib.safety_rx_hook(packet(self.mid.make_can_msg('PSCM', 2, {'PSCM_ANGLE_SENSOR': self.wheel})))
    for msg in sent:
      accepted = self.lib.safety_tx_hook(packet(msg))
      if msg[0] == LCA_5:
        self.lca_5.append((self.frame - 1, accepted))
        if accepted:
          self.rack_cmd, self.rack_cmd_frame = _lca_5_angle(msg[1]), self.frame - 1
    return given, sent


@pytest.mark.parametrize('identity', CMA)
@pytest.mark.parametrize('phase', (0, 1))
@pytest.mark.parametrize('cycles', FREEZES)
def test_only_the_newest_frame_is_replaced_after_a_card_freeze(identity, phase, cycles):
  drive = FreezeDrive(identity)
  drive.run(60 + phase, True, 0.)
  given, sent = drive.freeze(cycles)
  waiting, copies = Counter(m[0] for m in given), Counter(m[0] for m in sent)
  assert set(waiting) == {address for address, _ in REPLACED}
  for address, count in waiting.items():
    assert copies[address] == (count if count <= MAX_WAITING_FRAMES else 1), hex(address)
  assert _lca_5_counters(sent) == _lca_5_counters(given)[-copies[LCA_5]:]


@pytest.mark.parametrize('identity', CMA)
@pytest.mark.parametrize('card', (True, False))
@pytest.mark.parametrize('phase', (0, 1))
@pytest.mark.parametrize('wheel_change', (-2., 2.))
@pytest.mark.parametrize('cycles', FREEZES)
def test_steering_is_accepted_after_the_wheel_moves_during_a_freeze(identity, card, phase, wheel_change, cycles):
  drive = FreezeDrive(identity)
  drive.run(60 + phase, True, 0.)
  start = len(drive.lca_5)
  drive.freeze(cycles, card=card, wheel_change=wheel_change)
  drive.run(150, True, TARGET)
  assert all(accepted for _, accepted in drive.lca_5[start:])
  assert drive.wheel == pytest.approx(TARGET, abs=0.1)


@pytest.mark.parametrize('identity', CMA)
@pytest.mark.parametrize('speed,late_wheel_change', ((6.6, -1.), (6.6, 1.), (23.5, -0.3), (23.5, 0.3)))
def test_first_command_after_a_gap_tolerates_a_moving_wheel(identity, speed, late_wheel_change):
  drive = FreezeDrive(identity, speed=speed)
  drive.run(60, True, 0.)
  start, wheel = len(drive.lca_5), drive.wheel
  _, sent = drive.freeze(10, late_wheel_change=late_wheel_change)
  assert [_lca_5_angle(m[1]) for m in sent if m[0] == LCA_5] == pytest.approx([wheel], abs=0.06)
  drive.run(150, True, TARGET)
  assert all(accepted for _, accepted in drive.lca_5[start:])
