"""Convert the populated A0 thermistor channel without opening a serial port."""

from dataclasses import dataclass
import math

from src.config_loader import validate_config
from src.teensy_interface import SensorFrame

KELVIN_OFFSET = 273.15


@dataclass(frozen=True)
class ThermistorMeasurement:
    """Resistance and temperature estimate with explicit calibration status."""

    adc_count: int
    resistance_ohm: float
    temperature_c: float
    fixed_resistance_calibrated: bool
    temperature_offset_applied: bool


class Thermistor:
    """Interpret the documented fixed-resistor-high, NTC-low voltage divider."""

    def __init__(self, hardware: dict, calibration: dict):
        """Store validated divider parameters and optional measured corrections.

        Args:
            hardware: Complete hardware configuration.
            calibration: Complete calibration configuration.
        """
        validate_config("hardware", hardware)
        validate_config("calibration", calibration)
        self.config = dict(hardware["thermistor"])
        self.calibration = dict(calibration["thermistor"])
        self.adc_max = (1 << self.config["adc_resolution_bits"]) - 1

    def convert(self, frame: SensorFrame) -> ThermistorMeasurement:
        """Convert the populated A0 channel using the nominal beta model.

        Args:
            frame: Raw Teensy sample; IMU validity is independent of ADC data.

        Returns:
            Resistance and estimated temperature, with correction flags.

        Raises:
            ValueError: For ADC rails, invalid counts or a nonphysical result.
        """
        # Only A0 is populated in the currently deployed firmware.
        adc = frame.thermistor_adc[0]
        if type(adc) is not int or not 0 < adc < self.adc_max:
            raise ValueError(f"A0 ADC {adc!r} outside usable range; check divider/open/short")

        # The divider is ratiometric if the supply and ADC reference are shared.
        measured_r = self.calibration["fixed_resistance_ohm"]
        fixed_r = self.config["fixed_resistance_ohm"] if measured_r is None else measured_r
        resistance = fixed_r * adc / (self.adc_max - adc)

        # Apply the nominal NTC beta model in kelvin before converting to Celsius.
        reference_k = self.config["nominal_temperature_c"] + KELVIN_OFFSET
        inverse_k = 1 / reference_k + math.log(resistance / self.config["nominal_resistance_ohm"]) / self.config["beta_k"]
        if not math.isfinite(inverse_k) or inverse_k <= 0:
            raise ValueError("Nonphysical beta-model temperature")
        temperature = 1 / inverse_k - KELVIN_OFFSET

        # A measured additive offset is reference temperature minus model temperature.
        offset = self.calibration["temperature_offset_c"]
        if offset is not None:
            temperature += offset
        if not math.isfinite(temperature) or temperature <= -KELVIN_OFFSET:
            raise ValueError("Nonphysical corrected temperature")
        return ThermistorMeasurement(adc, resistance, temperature,
                                     measured_r is not None, offset is not None)
