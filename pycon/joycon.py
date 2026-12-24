import time
from threading import Lock, Thread
from typing import Optional, Tuple

import hid

from .constants import (
    JOYCON_L_PRODUCT_ID,
    JOYCON_PRODUCT_IDS,
    JOYCON_R_PRODUCT_ID,
    JOYCON_VENDOR_ID,
)

# TODO: disconnect, power off sequence


class JoyCon:
    _INPUT_REPORT_SIZE = 49
    _INPUT_REPORT_PERIOD = 0.015
    _RUMBLE_DATA = b"\x00\x01\x40\x40\x00\x01\x40\x40"

    vendor_id: int
    product_id: int
    serial: Optional[str]
    simple_mode: bool
    color_body: Tuple[int, int, int]
    color_btn: Tuple[int, int, int]
    stick_cal: list

    def __init__(
        self,
        vendor_id: int,
        product_id: int,
        serial: Optional[str] = None,
        simple_mode: bool = False,
        strict_spi: bool = False,
    ):
        if vendor_id != JOYCON_VENDOR_ID:
            raise ValueError(f"vendor_id is invalid: {vendor_id!r}")

        if product_id not in JOYCON_PRODUCT_IDS:
            raise ValueError(f"product_id is invalid: {product_id!r}")

        self.vendor_id = vendor_id
        self.product_id = product_id
        self.serial = serial
        self.simple_mode = simple_mode
        self.strict_spi = strict_spi

        # Default fallbacks when knockoff firmware omits SPI blocks
        self.color_body = (0x82, 0x82, 0x82)
        self.color_btn = (0x0F, 0x0F, 0x0F)
        self.deadzone = 120  # Raw 12-bit stick deadzone around center (~0x800)
        self.stick_cal = [0x0A00, 0x0A00, 0x0800, 0x0800, 0x0600, 0x0600]

        # setup internal state
        self._io_lock = Lock()
        self._running = True
        self._input_hooks = []
        self._input_report = bytearray(self._INPUT_REPORT_SIZE)
        self._packet_number = 0
        self.set_accel_calibration((0, 0, 0), (1, 1, 1))

        # connect to joycon
        self._joycon_device = self._open(vendor_id, product_id, serial=serial)
        self._read_joycon_data()
        self._setup_sensors()

        # start talking with the joycon in a daemon thread
        Thread(target=self._update_input_report, daemon=True).start()

    def _open(self, vendor_id, product_id, serial):
        try:
            if hasattr(hid, "device"):  # hidapi
                dev = hid.device()
                dev.open(vendor_id, product_id, serial)
            elif hasattr(hid, "Device"):  # hid
                dev = hid.Device(vendor_id, product_id, serial)
            else:
                raise Exception("Implementation of hid is not recognized!")
            if hasattr(dev, "set_nonblocking"):
                dev.set_nonblocking(1)
        except IOError as e:
            raise IOError("joycon connect failed") from e
        return dev

    def _close(self):
        self._running = False
        with self._io_lock:
            if self._joycon_device:
                try:
                    self._joycon_device.close()
                finally:
                    self._joycon_device = None

    def _read_input_report_locked(self) -> bytes:
        if not self._joycon_device:
            return b""
        data = self._joycon_device.read(self._INPUT_REPORT_SIZE)
        return bytes(data) if data else b""

    def _write_output_report_locked(self, command: bytes, subcommand: bytes, argument: bytes):
        if not self._joycon_device:
            return

        pkt = b"".join([
            command,
            self._packet_number.to_bytes(1, byteorder="little"),
            self._RUMBLE_DATA,
            subcommand,
            argument,
        ]).ljust(self._INPUT_REPORT_SIZE, b"\x00")

        self._joycon_device.write(pkt)
        self._packet_number = (self._packet_number + 1) & 0xF

    def _write_output_report(self, command: bytes, subcommand: bytes, argument: bytes):
        with self._io_lock:
            self._write_output_report_locked(command, subcommand, argument)

    def _send_subcmd_get_response(self, subcommand: bytes, argument: bytes, timeout: float = 0.5) -> Tuple[bool, bytes]:
        with self._io_lock:
            self._write_output_report_locked(b"\x01", subcommand, argument)
            deadline = time.monotonic() + timeout

            while time.monotonic() < deadline:
                report = self._read_input_report_locked()
                if not report:
                    time.sleep(0.005)
                    continue
                if report[0] == 0x30:
                    # Keep latest 0x30 snapshot while waiting for 0x21
                    if len(report) >= self._INPUT_REPORT_SIZE:
                        self._input_report = bytearray(report[: self._INPUT_REPORT_SIZE])
                elif report[0] == 0x21 and len(report) > 13:
                    # Handle both standard [13]=0x90 and knockoff-shifted subcmd byte
                    ack = bool(report[13] & 0x80)
                    return ack, report[13:]

        return False, b""

    def _spi_flash_read(self, address: int, size: int) -> Optional[bytes]:
        if size > 0x1D:
            raise ValueError(f"SPI read size {size} exceeds max 0x1D")

        argument = address.to_bytes(4, "little") + size.to_bytes(1, "little")
        ack, data = self._send_subcmd_get_response(b"\x10", argument)

        if not ack or len(data) < 2 or data[:2] != b"\x90\x10":
            msg = f"SPI read @ 0x{address:06X} (len={size}) did not return ACK 0x9010: {data.hex(' ')}"
            if self.strict_spi:
                raise IOError(msg)
            return None

        if len(data) >= 7 and data[2:7] == argument:
            return data[7 : 7 + size]

        # Some knockoffs return ACK 0x9010 with slightly shifted echo layout
        if len(data) >= 2 + size:
            return data[2 : 2 + size]

        return None

    def _update_input_report(self):  # daemon thread
        try:
            while self._running and self._joycon_device:
                with self._io_lock:
                    if not self._joycon_device:
                        break
                    report = self._read_input_report_locked()

                if not report:
                    time.sleep(0.005)
                    continue

                if report[0] == 0x30:
                    self._input_report = bytearray(report[: self._INPUT_REPORT_SIZE])
                    Thread(target=self._input_hook_caller, daemon=True).start()
        except OSError:
            print("connection closed")

    def _input_hook_caller(self):
        for callback in self._input_hooks:
            callback(self)

    def _read_joycon_data(self):
        color_data = self._spi_flash_read(0x6050, 6)
        if color_data and len(color_data) >= 6:
            self.color_body = tuple(color_data[:3])
            self.color_btn = tuple(color_data[3:6])

        self._read_stick_calibration_data()

        buf = self._spi_flash_read(0x6086 if self.is_left() else 0x6098, 16)
        if buf and len(buf) >= 5:
            dz = ((buf[4] << 8) & 0xF00) | buf[3]
            if 0 < dz < 1000:
                self.deadzone = dz

        imu_cal = None
        user_tag = self._spi_flash_read(0x8026, 2)
        if user_tag == b"\xB2\xA1":
            imu_cal = self._spi_flash_read(0x8028, 24)
        else:
            imu_cal = self._spi_flash_read(0x6020, 24)

        if imu_cal and len(imu_cal) >= 12 and any(b != 0 for b in imu_cal[:12]):
            self.set_accel_calibration(
                (
                    self._to_int16le_from_2bytes(imu_cal[0], imu_cal[1]),
                    self._to_int16le_from_2bytes(imu_cal[2], imu_cal[3]),
                    self._to_int16le_from_2bytes(imu_cal[4], imu_cal[5]),
                ),
                (
                    self._to_int16le_from_2bytes(imu_cal[6], imu_cal[7]),
                    self._to_int16le_from_2bytes(imu_cal[8], imu_cal[9]),
                    self._to_int16le_from_2bytes(imu_cal[10], imu_cal[11]),
                ),
            )

    def _read_stick_calibration_data(self):
        user_addr = 0x8012 if self.is_left() else 0x801D
        factory_addr = 0x603D if self.is_left() else 0x6046

        buf = self._spi_flash_read(user_addr, 9)
        if not buf or all(b == 0xFF or b == 0x00 for b in buf):
            buf = self._spi_flash_read(factory_addr, 9)

        if not buf or len(buf) < 9:
            return

        x_max = ((buf[1] << 8) & 0xF00) | buf[0]
        y_max = (buf[2] << 4) | (buf[1] >> 4)
        x_ctr = ((buf[4] << 8) & 0xF00) | buf[3]
        y_ctr = (buf[5] << 4) | (buf[4] >> 4)
        x_min = ((buf[7] << 8) & 0xF00) | buf[6]
        y_min = (buf[8] << 4) | (buf[7] >> 4)

        # Sanity-check decoded 12-bit ranges before applying
        if all(0 < v < 0x0FFF for v in (x_max, y_max, x_ctr, y_ctr, x_min, y_min)):
            dx_pos = max(1, x_max - x_ctr)
            dy_pos = max(1, y_max - y_ctr)
            dx_neg = max(1, x_ctr - x_min)
            dy_neg = max(1, y_ctr - y_min)
            self.stick_cal = [dx_pos, dy_pos, x_ctr, y_ctr, dx_neg, dy_neg]

    def _setup_sensors(self):
        # Enable 6 axis sensors
        self._write_output_report(b"\x01", b"\x40", b"\x01")
        time.sleep(0.02)
        # Change format of input report to 0x30 (full standard + IMU)
        self._write_output_report(b"\x01", b"\x03", b"\x30")
        time.sleep(0.02)

    @staticmethod
    def _to_int16le_from_2bytes(hbytebe: int, lbytebe: int) -> int:
        uint16le = (lbytebe << 8) | hbytebe
        return uint16le if uint16le < 32768 else uint16le - 65536

    def _get_nbit_from_input_report(self, offset_byte: int, offset_bit: int, nbit: int) -> int:
        if offset_byte >= len(self._input_report):
            return 0
        byte = self._input_report[offset_byte]
        return (byte >> offset_bit) & ((1 << nbit) - 1)

    def __del__(self):
        self._close()

    def set_accel_calibration(self, offset_xyz=None, coeff_xyz=None):
        if offset_xyz and coeff_xyz:
            self._ACCEL_OFFSET_X, self._ACCEL_OFFSET_Y, self._ACCEL_OFFSET_Z = offset_xyz
            cx, cy, cz = coeff_xyz
            self._ACCEL_COEFF_X = (1.0 / max(1.0, (cx - self._ACCEL_OFFSET_X))) * 4.0
            self._ACCEL_COEFF_Y = (1.0 / max(1.0, (cy - self._ACCEL_OFFSET_Y))) * 4.0
            self._ACCEL_COEFF_Z = (1.0 / max(1.0, (cz - self._ACCEL_OFFSET_Z))) * 4.0

    def get_actual_stick_value(self, pre_cal: int, orientation: int) -> float:
        diff = pre_cal - self.stick_cal[2 + orientation]
        if abs(diff) < self.deadzone:
            return 0.0
        if diff > 0:
            return diff / self.stick_cal[orientation]
        return diff / self.stick_cal[4 + orientation]

    def register_update_hook(self, callback):
        self._input_hooks.append(callback)
        return callback

    def is_left(self) -> bool:
        return self.product_id == JOYCON_L_PRODUCT_ID

    def is_right(self) -> bool:
        return self.product_id == JOYCON_R_PRODUCT_ID

    def get_battery_charging(self):
        return self._get_nbit_from_input_report(2, 4, 1)

    def get_battery_level(self):
        return self._get_nbit_from_input_report(2, 5, 3)

    def get_button_y(self):
        return self._get_nbit_from_input_report(3, 0, 1)

    def get_button_x(self):
        return self._get_nbit_from_input_report(3, 1, 1)

    def get_button_b(self):
        return self._get_nbit_from_input_report(3, 2, 1)

    def get_button_a(self):
        return self._get_nbit_from_input_report(3, 3, 1)

    def get_button_right_sr(self):
        return self._get_nbit_from_input_report(3, 4, 1)

    def get_button_right_sl(self):
        return self._get_nbit_from_input_report(3, 5, 1)

    def get_button_r(self):
        return self._get_nbit_from_input_report(3, 6, 1)

    def get_button_zr(self):
        return self._get_nbit_from_input_report(3, 7, 1)

    def get_button_minus(self):
        return self._get_nbit_from_input_report(4, 0, 1)

    def get_button_plus(self):
        return self._get_nbit_from_input_report(4, 1, 1)

    def get_button_r_stick(self):
        return self._get_nbit_from_input_report(4, 2, 1)

    def get_button_l_stick(self):
        return self._get_nbit_from_input_report(4, 3, 1)

    def get_button_home(self):
        return self._get_nbit_from_input_report(4, 4, 1)

    def get_button_capture(self):
        return self._get_nbit_from_input_report(4, 5, 1)

    def get_button_charging_grip(self):
        return self._get_nbit_from_input_report(4, 7, 1)

    def get_button_down(self):
        return self._get_nbit_from_input_report(5, 0, 1)

    def get_button_up(self):
        return self._get_nbit_from_input_report(5, 1, 1)

    def get_button_right(self):
        return self._get_nbit_from_input_report(5, 2, 1)

    def get_button_left(self):
        return self._get_nbit_from_input_report(5, 3, 1)

    def get_button_left_sr(self):
        return self._get_nbit_from_input_report(5, 4, 1)

    def get_button_left_sl(self):
        return self._get_nbit_from_input_report(5, 5, 1)

    def get_button_l(self):
        return self._get_nbit_from_input_report(5, 6, 1)

    def get_button_zl(self):
        return self._get_nbit_from_input_report(5, 7, 1)

    def get_stick_left_horizontal(self):
        if not self.is_left():
            return 0
        pre_cal = self._get_nbit_from_input_report(6, 0, 8) | (
            self._get_nbit_from_input_report(7, 0, 4) << 8
        )
        return self.get_actual_stick_value(pre_cal, 0)

    def get_stick_left_vertical(self):
        if not self.is_left():
            return 0
        pre_cal = self._get_nbit_from_input_report(7, 4, 4) | (
            self._get_nbit_from_input_report(8, 0, 8) << 4
        )
        return self.get_actual_stick_value(pre_cal, 1)

    def get_stick_right_horizontal(self):
        if self.is_left():
            return 0
        pre_cal = self._get_nbit_from_input_report(9, 0, 8) | (
            self._get_nbit_from_input_report(10, 0, 4) << 8
        )
        return self.get_actual_stick_value(pre_cal, 0)

    def get_stick_right_vertical(self):
        if self.is_left():
            return 0
        pre_cal = self._get_nbit_from_input_report(10, 4, 4) | (
            self._get_nbit_from_input_report(11, 0, 8) << 4
        )
        return self.get_actual_stick_value(pre_cal, 1)

    def get_accels(self):
        input_report = bytes(self._input_report)
        return [
            (
                self.get_accel_x(input_report, sample_idx=idx),
                self.get_accel_y(input_report, sample_idx=idx),
                self.get_accel_z(input_report, sample_idx=idx),
            )
            for idx in range(3)
        ]

    def get_accel_x(self, input_report=None, sample_idx=0):
        if input_report is None:
            input_report = self._input_report
        if sample_idx not in (0, 1, 2):
            raise IndexError("sample_idx should be between 0 and 2")
        data = self._to_int16le_from_2bytes(
            input_report[13 + sample_idx * 12],
            input_report[14 + sample_idx * 12],
        )
        return data * self._ACCEL_COEFF_X

    def get_accel_y(self, input_report=None, sample_idx=0):
        if input_report is None:
            input_report = self._input_report
        if sample_idx not in (0, 1, 2):
            raise IndexError("sample_idx should be between 0 and 2")
        data = self._to_int16le_from_2bytes(
            input_report[15 + sample_idx * 12],
            input_report[16 + sample_idx * 12],
        )
        return data * self._ACCEL_COEFF_Y * (1 if self.is_left() else -1)

    def get_accel_z(self, input_report=None, sample_idx=0):
        if input_report is None:
            input_report = self._input_report
        if sample_idx not in (0, 1, 2):
            raise IndexError("sample_idx should be between 0 and 2")
        data = self._to_int16le_from_2bytes(
            input_report[17 + sample_idx * 12],
            input_report[18 + sample_idx * 12],
        )
        return data * self._ACCEL_COEFF_Z * (1 if self.is_left() else -1)

    def get_status(self) -> dict:
        return {
            "battery": {
                "charging": self.get_battery_charging(),
                "level": self.get_battery_level(),
            },
            "buttons": {
                "right": {
                    "y": self.get_button_y(),
                    "x": self.get_button_x(),
                    "b": self.get_button_b(),
                    "a": self.get_button_a(),
                    "sr": self.get_button_right_sr(),
                    "sl": self.get_button_right_sl(),
                    "r": self.get_button_r(),
                    "zr": self.get_button_zr(),
                },
                "shared": {
                    "minus": self.get_button_minus(),
                    "plus": self.get_button_plus(),
                    "r-stick": self.get_button_r_stick(),
                    "l-stick": self.get_button_l_stick(),
                    "home": self.get_button_home(),
                    "capture": self.get_button_capture(),
                    "charging-grip": self.get_button_charging_grip(),
                },
                "left": {
                    "down": self.get_button_down(),
                    "up": self.get_button_up(),
                    "right": self.get_button_right(),
                    "left": self.get_button_left(),
                    "sr": self.get_button_left_sr(),
                    "sl": self.get_button_left_sl(),
                    "l": self.get_button_l(),
                    "zl": self.get_button_zl(),
                },
            },
            "analog-sticks": {
                "left": {
                    "horizontal": self.get_stick_left_horizontal(),
                    "vertical": self.get_stick_left_vertical(),
                },
                "right": {
                    "horizontal": self.get_stick_right_horizontal(),
                    "vertical": self.get_stick_right_vertical(),
                },
            },
            "accel": self.get_accels(),
        }

    def disconnect_device(self):
        self._write_output_report(b"\x01", b"\x06", b"\x00")