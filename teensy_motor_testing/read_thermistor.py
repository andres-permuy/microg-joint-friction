import argparse
import math
import time
import serial
from teensy_template import BAUD_RATE, TIMEOUT, find_teensy, send_command


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', help='Serial device path; auto-detected by default')
    args = parser.parse_args()
    port = args.port or find_teensy()
    print(f'Connected Teensy: {port}')
    with serial.Serial(port, BAUD_RATE, timeout=TIMEOUT,
                       write_timeout=TIMEOUT) as teensy:
        time.sleep(1)
        teensy.reset_input_buffer()
        while True:
            try:
                response = send_command(teensy, 'SAMPLE')
                if response == 'UNKNOWN_COMMAND':
                    raise SystemExit('Installed firmware does not support SAMPLE.')
                fields = response.split(',')
                if len(fields) != 14:
                    print(f'Invalid sample: {response}', flush=True)
                else:
                    raw = int(fields[9])
                    if 0 < raw < 4095:
                        resistance = 10000 * raw / (4095 - raw)
                        temp_c = 1 / (1 / 298.15 + math.log(resistance / 10000) / 3988) - 273.15
                        print(f'A0: {raw} counts | approx. {temp_c:.1f} °C', flush=True)
                    else:
                        print(f'A0: {raw} counts | check thermistor wiring', flush=True)
            except (RuntimeError, ValueError) as exc:
                print(f'Invalid sample: {exc}', flush=True)
            time.sleep(1)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nStopped.')
    except (serial.SerialException, RuntimeError) as exc:
        raise SystemExit(f'Communication failed: {exc}')
