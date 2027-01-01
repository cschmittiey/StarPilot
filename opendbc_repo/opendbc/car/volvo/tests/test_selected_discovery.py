"""A selected Volvo queries only its declared bus 0, even when the car is asleep at startup."""
from dataclasses import replace
from unittest import mock

import pytest

from opendbc.car import Bus, car_helpers, fw_versions
from opendbc.car.can_definitions import CanData
from opendbc.car.flexray_box import CANID_HEARTBEAT, HEARTBEAT_LEN, build_heartbeat
from opendbc.car.volvo.discovery import NORMAL_BUS_LAYOUT
from opendbc.car.volvo.fingerprints import FINGERPRINTS
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, FLEXRAY_BOX_BUS, VolvoFlags, VolvoSafetyFlags, VolvoSPAPlatformConfig

VIN = 'YV1ZWA8U0R1000001'
V60_ENGINE = b'31361041 AJ\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'


class VolvoCan:
  """No Volvo traffic (car asleep). Optionally answers the VIN and V60 engine queries on bus 0."""
  def __init__(self, *, answers=False):
    self.clock = 0.
    self.answers = answers
    self.frames = []
    self.pending = {}
    self.sent = []

  def send(self, messages):
    self.sent.extend(messages)
    if not self.answers:
      return
    for message in messages:
      if message.src != 0:
        continue
      payload = message.dat
      if payload[0] >> 4 == 3:
        self.frames.extend(self.pending.pop(message.address, []))
      elif payload[0] >> 4 == 0:
        request = payload[1:1 + payload[0]]
        if message.address in (0x7DF, 0x7E0) and request == b'\x22\xf1\x90':
          self.reply(0x7E0, 0x7E8, b'\x62\xf1\x90' + VIN.encode())
        elif message.address == 0x7E0 and request == b'\x22\xf1\xa2':
          self.reply(0x7E0, 0x7E8, b'\x62\xf1\xa2' + V60_ENGINE)

  def reply(self, tx, rx, value):
    self.frames.append(CanData(rx, bytes([0x10 | len(value) >> 8, len(value) & 0xFF]) + value[:6], 0))
    self.pending[tx] = [CanData(rx, bytes([0x20 | (i + 1) % 16]) + value[start:start + 7] +
                               bytes(max(0, 7 - len(value[start:start + 7]))), 0)
                        for i, start in enumerate(range(6, len(value), 7))]

  def recv(self, wait_for_one=False):
    self.clock += .001
    values, self.frames = self.frames, []
    return [values]


class FlexRayBoxOnObdPins(VolvoCan):
  def __init__(self):
    super().__init__()
    self.obd = False

  def set_obd(self, enabled):
    self.obd = enabled

  def recv(self, wait_for_one=False):
    if self.obd:
      self.frames.append(CanData(CANID_HEARTBEAT, build_heartbeat(0, mitm=False), 1))
    return super().recv(wait_for_one)


def spa(candidate):
  return isinstance(CAR(candidate).config, VolvoSPAPlatformConfig)


def discover(peer, candidate, *, cached=None, env_selection=False):
  callbacks = []

  def set_obd_multiplexing(enabled):
    callbacks.append(enabled)
    if hasattr(peer, 'set_obd'):
      peer.set_obd(enabled)
  with mock.patch.dict(car_helpers.os.environ, {'FINGERPRINT': str(candidate) if env_selection else '',
                                               'SKIP_FW_QUERY': '', 'DISABLE_FW_CACHE': ''}), \
       mock.patch.object(car_helpers.time, 'monotonic', side_effect=lambda: peer.clock), \
       mock.patch.object(car_helpers.time, 'sleep', side_effect=lambda seconds: setattr(peer, 'clock', peer.clock + seconds)), \
       mock.patch.object(car_helpers, 'get_present_ecus', return_value=set()) as present, \
       mock.patch.object(car_helpers, 'get_fw_versions_ordered', return_value=[]) as generic:
    ci = car_helpers.get_car(peer.recv, peer.send, set_obd_multiplexing, False, False, cached,
                             forced_candidate=None if env_selection else candidate)
  present.assert_not_called()
  generic.assert_not_called()
  return ci, callbacks


@pytest.mark.parametrize('candidate', list(CAR))
def test_selected_volvo_never_switches_to_the_obd_port_while_the_car_is_asleep(candidate):
  peer = VolvoCan()
  ci, callbacks = discover(peer, candidate)
  # SPA only listens on the OBD pins for a FlexRay box, never sends there, and switches back without one
  assert callbacks and set(callbacks) == ({False, True} if spa(candidate) else {False}) and callbacks[-1] is False
  assert peer.sent and all(frame.src == 0 for frame in peer.sent)
  assert not ci.CP.flags & VolvoFlags.FLEXRAY_BOX
  assert ci.CP.carFingerprint == candidate
  assert ci.CP.fingerprintSource == car_helpers.CarParams.FingerprintSource.fixed


def test_selected_v60_still_reads_its_vin_and_engine_firmware_on_bus0():
  peer = VolvoCan(answers=True)
  ci, callbacks = discover(peer, CAR.VOLVO_V60)
  assert set(callbacks) == {False} and all(frame.src == 0 for frame in peer.sent)
  assert ci.CP.carVin == VIN
  assert [(fw.ecu, fw.address, fw.bus, fw.fwVersion) for fw in ci.CP.carFw] == [('engine', 0x7E0, 0, V60_ENGINE)]


def test_environment_selection_uses_same_query_wiring():
  peer = VolvoCan()
  _, callbacks = discover(peer, CAR.VOLVO_S60_RECHARGE, env_selection=True)
  assert callbacks[-1] is False and all(frame.src == 0 for frame in peer.sent)


@pytest.mark.parametrize('candidate', [c for c in CAR if spa(c)])
def test_selected_spa_finds_a_flexray_box_on_the_obd_pins(candidate):
  peer = FlexRayBoxOnObdPins()
  ci, callbacks = discover(peer, candidate)
  assert callbacks[-1] is True  # bus 1 stays on the OBD pins through CAN fingerprinting
  assert peer.sent and all(frame.src == 0 for frame in peer.sent)
  assert ci.CP.flags & VolvoFlags.FLEXRAY_BOX
  assert ci.CP.safetyConfigs[0].safetyParam == VolvoSafetyFlags.FLEXRAY_BOX


@pytest.mark.parametrize('candidate', [c for c in CAR if not spa(c)])
def test_other_volvos_do_not_probe_the_obd_pins(candidate):
  peer = FlexRayBoxOnObdPins()
  ci, callbacks = discover(peer, candidate)
  assert set(callbacks) == {False}
  assert not ci.CP.flags & VolvoFlags.FLEXRAY_BOX


def test_stale_other_vehicle_cache_is_not_used_for_a_volvo_selection():
  stale = CarInterface.get_non_essential_params(CAR.VOLVO_V60)
  stale.carVin = VIN
  stale.carFw = [{'ecu': 'engine', 'address': 0x7E0, 'fwVersion': V60_ENGINE, 'brand': 'volvo', 'bus': 0}]
  peer = VolvoCan()
  ci, _ = discover(peer, CAR.VOLVO_S60_RECHARGE, cached=stale)
  assert peer.sent and all(frame.src == 0 for frame in peer.sent)
  assert ci.CP.carFingerprint == CAR.VOLVO_S60_RECHARGE and not ci.CP.carFw


@pytest.mark.parametrize('registry', ['configured', 'effective'])
@pytest.mark.parametrize('change', ['bus1', 'empty'])
def test_volvo_scope_requires_unchanged_declared_and_effective_query_bus(registry, change):
  if registry == 'configured':
    target, name = fw_versions.FW_QUERY_CONFIGS['volvo'], 'requests'
    altered = [replace(request, bus=1) for request in target.requests] if change == 'bus1' else []
  else:
    target, name = fw_versions, 'REQUESTS'
    altered = [(brand, config, replace(request, bus=1) if brand == 'volvo' else request)
               for brand, config, request in fw_versions.REQUESTS] if change == 'bus1' else [
                 item for item in fw_versions.REQUESTS if item[0] != 'volvo']
  with mock.patch.object(target, name, altered):
    assert not car_helpers._volvo_fw_uses_normal_bus0()
    with pytest.raises(ValueError, match='Volvo discovery topology'):
      car_helpers.fingerprint(mock.Mock(), mock.Mock(), mock.Mock(), None, known_volvo_bus0=True)


def test_discovery_does_not_waive_the_can2_interrupt_fault():
  from openpilot.cereal import log
  from openpilot.starpilot.aol.panda_faults import blocking_fault_list
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_S60_RECHARGE)
  assert blocking_fault_list([log.PandaState.FaultType.interruptRateCan2], cp)


def test_without_the_selection_scope_an_asleep_car_falls_into_the_obd_scan():
  peer = VolvoCan()
  callbacks = []
  with mock.patch.dict(car_helpers.os.environ, {'FINGERPRINT': '', 'SKIP_FW_QUERY': '', 'DISABLE_FW_CACHE': ''}), \
       mock.patch.object(car_helpers.time, 'monotonic', side_effect=lambda: peer.clock), \
       mock.patch.object(car_helpers.time, 'sleep', side_effect=lambda seconds: setattr(peer, 'clock', peer.clock + seconds)), \
       mock.patch.object(car_helpers, 'get_present_ecus', return_value=set()), \
       mock.patch.object(car_helpers, 'get_fw_versions_ordered', return_value=[]), \
       mock.patch.object(car_helpers, '_volvo_fw_uses_normal_bus0', return_value=False):
    car_helpers.get_car(peer.recv, peer.send, callbacks.append, False, False, forced_candidate=CAR.VOLVO_S60_RECHARGE)
  assert True in callbacks
  assert any(frame.src == 1 for frame in peer.sent)


# ---- automatic fingerprinting (no forced candidate) ----

class AutoFlexRayCan(VolvoCan):
  """An awake Polestar 2 on the normal pins. With flexray_box, its heartbeat is on the OBD pins instead of
  the front_1 CAN traffic on bus 1; without (legacy CAN harness), bus 1 carries the normal front_1 layout."""
  def __init__(self, identity, *, flexray_box):
    super().__init__()
    self.identity = identity
    self.flexray_box = flexray_box
    self.obd = False
    self.reads = 0
    self.normal_frames = []
    for address, size in FINGERPRINTS[CAR(identity)][0].items():
      if address >= 0x800 or address in (0x7df, 0x7e0, 0x7e8) or size == 0:
        continue
      if flexray_box and (FLEXRAY_BOX_BUS, address) in NORMAL_BUS_LAYOUT:
        continue  # the box replaces the front_1 CAN traffic on bus 1
      if (0, address) in NORMAL_BUS_LAYOUT or (2, address) in NORMAL_BUS_LAYOUT:
        # The SPA mid bus is mirrored on bus 0 and bus 2
        self.normal_frames += [CanData(address, bytes(size), bus) for bus in (0, 2)]
      elif (1, address) in NORMAL_BUS_LAYOUT:
        self.normal_frames.append(CanData(address, bytes(size), 1))
      else:
        self.normal_frames.append(CanData(address, bytes(size), 0))
    if not flexray_box:
      for (bus, address), size in NORMAL_BUS_LAYOUT.items():
        if bus == FLEXRAY_BOX_BUS and not any(f.src == bus and f.address == address for f in self.normal_frames):
          self.normal_frames.append(CanData(address, bytes(size), bus))

  def set_obd(self, enabled):
    self.obd = enabled

  def recv(self, wait_for_one=False):
    packets = super().recv(wait_for_one)
    frames = [f for f in self.normal_frames if f.src != FLEXRAY_BOX_BUS]
    if self.obd:
      if self.flexray_box:
        frames.append(CanData(CANID_HEARTBEAT, build_heartbeat(self.reads, comma_alive=False), FLEXRAY_BOX_BUS))
    else:
      frames += [f for f in self.normal_frames if f.src == FLEXRAY_BOX_BUS]
    self.reads += 1
    packets[0].extend(frames)
    return packets


def discover_auto(peer, *, cached=None):
  callbacks = []

  def set_obd_multiplexing(enabled):
    callbacks.append(enabled)
    peer.set_obd(enabled)

  with mock.patch.dict(car_helpers.os.environ, {'FINGERPRINT': '', 'SKIP_FW_QUERY': '', 'DISABLE_FW_CACHE': ''}), \
       mock.patch.object(car_helpers.time, 'monotonic', side_effect=lambda: peer.clock), \
       mock.patch.object(car_helpers.time, 'sleep', side_effect=lambda seconds: setattr(peer, 'clock', peer.clock + seconds)), \
       mock.patch.object(car_helpers, 'get_present_ecus', return_value=set()), \
       mock.patch.object(car_helpers, 'get_fw_versions_ordered', return_value=[]):
    ci = car_helpers.get_car(peer.recv, peer.send, set_obd_multiplexing, False, False, cached, forced_candidate=None)
  return ci, callbacks


@pytest.mark.parametrize('flexray_box', (True, False), ids=('flexray_box', 'legacy_can_harness'))
def test_auto_fingerprint_detects_box_and_legacy_harness(flexray_box):
  peer = AutoFlexRayCan('POLESTAR_2', flexray_box=flexray_box)
  ci, callbacks = discover_auto(peer)
  assert ci.CP.carFingerprint == CAR.POLESTAR_2
  assert ci.CP.fingerprintSource == car_helpers.CarParams.FingerprintSource.can
  assert bool(ci.CP.flags & VolvoFlags.FLEXRAY_BOX) == flexray_box
  assert ci.CP.safetyConfigs[0].safetyParam == (VolvoSafetyFlags.FLEXRAY_BOX if flexray_box else 0)
  assert (Bus.adas in ci.can_parsers) == flexray_box and (Bus.pt in ci.can_parsers) != flexray_box
  assert callbacks[-1] is flexray_box
  assert not any(frame.src == FLEXRAY_BOX_BUS for frame in peer.sent)
  if not flexray_box:
    assert True not in callbacks  # the legacy normal harness never switches to the OBD pins


@pytest.mark.parametrize('flexray_box', (True, False), ids=('flexray_box', 'legacy_can_harness'))
def test_cached_auto_fingerprint_still_detects_the_box(flexray_box):
  cached = CarInterface.get_non_essential_params(CAR.POLESTAR_2)
  cached.carVin = VIN
  cached.carFw = [{'ecu': 'engine', 'address': 0x7E0, 'fwVersion': b'S60', 'brand': 'volvo', 'bus': 0}]
  peer = AutoFlexRayCan('POLESTAR_2', flexray_box=flexray_box)
  ci, callbacks = discover_auto(peer, cached=cached)
  assert ci.CP.carFingerprint == CAR.POLESTAR_2
  assert bool(ci.CP.flags & VolvoFlags.FLEXRAY_BOX) == flexray_box
  assert ci.CP.safetyConfigs[0].safetyParam == (VolvoSafetyFlags.FLEXRAY_BOX if flexray_box else 0)
  assert callbacks[-1] is flexray_box
