import math
import time
import serial

try:
    with serial.Serial("/dev/ttyACM0", 115200, timeout=2) as teensy:
        time.sleep(1)
        teensy.reset_input_buffer()

        while True:
            teensy.write(b"SAMPLE\n")
            fields = teensy.readline().decode().strip().split(",")

            if len(fields) == 14:
                raw = int(fields[9])
                if 0 < raw < 4095:
                    resistance = 10000 * raw / (4095 - raw)
                    temp_c = 1 / (1 / 298.15 + math.log(resistance / 10000) / 3988) - 273.15
                    print(f"A0: {raw} counts | approx. {temp_c:.1f} °C", flush=True)
                else:
                    print(f"A0: {raw} counts | check thermistor wiring", flush=True)
            else:
                print("No valid sample received", flush=True)

            time.sleep(1)
except KeyboardInterrupt:
    print("\nStopped.")
