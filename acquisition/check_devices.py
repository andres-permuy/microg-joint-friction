"""Verify USB setup on the stationary apparatus before reserving a pass."""
import argparse
import math
import socket
import sys
from time import sleep

from acquisition.capture import DEVICE_LOCK
from acquisition.combined import configs, check_envelope
from src.imu import Imu
from src.roboclaw_interface import RoboClawInterface
from src.teensy_interface import TeensyInterface, UINT32_MAX
from src.thermistor import Thermistor


def check(teensy_only=False):
    cfg = configs()
    check_envelope(cfg)
    hw, cal = cfg['hardware'], cfg['calibration']
    imu, thermistor = Imu(hw, cal), Thermistor(hw, cal)
    with socket.socket(socket.AF_UNIX) as owner:
        owner.bind(DEVICE_LOCK)
        with TeensyInterface(hw) as teensy:
            print(f'Teensy {teensy.port}: {teensy.check_protocol()}')
            previous = None
            for index in range(5):
                frame = teensy.read_sample()
                if previous is not None:
                    if ((frame.sequence - previous.sequence) & UINT32_MAX) != 1:
                        raise ValueError('Teensy sample sequence jumped')
                    elapsed = (frame.device_time_us - previous.device_time_us) & UINT32_MAX
                    if not 0 < elapsed < 2**31:
                        raise ValueError('Teensy timestamp failed to advance')
                force = math.hypot(*imu.convert(frame).accel_g)
                temp = thermistor.convert(frame)
                print(f'  seq={frame.sequence}  |a|={force:.3f} g  A0={temp.adc_count}  surface={temp.temperature_c:.2f} °C')
                previous = frame
                if index < 4:
                    sleep(.1)
        if not teensy_only:
            with RoboClawInterface(hw) as controller:
                settings = controller.read_configuration()
                controller.require_configuration(settings)
                print(f"RoboClaw {hw['roboclaw']['port']}: {settings['expected_firmware']}, settings match")
    print('USB setup check passed.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--teensy-only', action='store_true', help='Check the sensor board independently')
    try:
        check(parser.parse_args().teensy_only)
    except (RuntimeError, OSError, ValueError) as exc:
        sys.exit(f'USB setup check failed: {exc}')
