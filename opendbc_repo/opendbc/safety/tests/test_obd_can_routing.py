import pytest

from opendbc.car.structs import CarParams
from opendbc.car.volvo.values import VolvoSafetyFlags
from opendbc.safety.tests.libsafety import libsafety_py

VOLVO_FLEXRAY_BOX = (CarParams.SafetyModel.volvo, VolvoSafetyFlags.FLEXRAY_BOX.value)


@pytest.mark.parametrize('release', (False, True))
def test_only_the_flexray_box_routes_bus_1_to_the_obd_pins(release, tmp_path):
  # Fill uninitialized locals with nonzero bytes, so a config that never sets obd_can_routing reads as true
  path = libsafety_py._build_libsafety(release=release, output_dir=tmp_path,
                                       extra_cflags=('-ftrivial-auto-var-init=pattern', '-fno-sanitize=bool'))
  safety = libsafety_py.ffi.dlopen(path)
  routed = [(mode, param) for mode in CarParams.SafetyModel.schema.enumerants.values() for param in range(0x10000)
            if safety.set_safety_hooks(mode, param) == 0 and safety.get_obd_can_routing()]
  assert routed == [VOLVO_FLEXRAY_BOX]
