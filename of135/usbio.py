"""USB transport for the Plustek OpticFilm 135 (07b3:1422).

Control transfers on endpoint 0 only: register reads, GPIO read and vendor
control-OUT writes. No bulk transfer yet. It never sets a configuration, claims
an interface or resets the device.

Writes pass through a motion guard: a transfer that would start the motor
(reg 0x0F non-zero) or a scan (reg 0x01 bit 0) is refused, and so are the SPI
flash and reset requests (wValue 0x8B).

Wire format, from the vendor macOS driver (ScanApi.framework, CIOUSB::ReadReg)
and matching the OpticFilm 135i notes in cgillinger/opticfilm135i-linux:

    register read   bmRequestType 0xC0, wValue (reg & 0x100) | 0x8E,
                    wIndex ((reg & 0xFF) << 8) | 0x22, 2 bytes back:
                    [value, 0x55]
    GPIO read       bmRequestType 0xC0, wValue 0x8A, wIndex 0x26FE, 1 byte back

bRequest: the vendor macOS driver sends 0xA0 for everything, the vendor Windows
driver (per the 135i captures) sends 0x04 for register reads and 0x0C for
one-byte reads. See docs/protocol.md.
"""

from __future__ import annotations

import libusb_package
import usb.backend.libusb1
import usb.core

VENDOR_ID = 0x07B3
PRODUCT_ID = 0x1422

_IN = 0xC0
_VALUE_GET_REGISTER = 0x8E
_VALUE_GPIO_READ = 0x8A
_INDEX_GPIO = 0x26FE
_ACK = 0x55
_TIMEOUT_MS = 1000

_OUT = 0x40
_BREQUEST_OUT = 0xA0  # what the vendor macOS driver sends; traced on this model
_VALUE_SET_REGISTER = 0x83
_VALUE_BUF_ENDACCESS = 0x8C
REG_SCAN, REG_MOVE = 0x01, 0x0F


class ScannerNotFound(Exception):
    pass


class ProtocolError(Exception):
    pass


class MotionRefused(Exception):
    pass


def check_no_motion(value: int, data: bytes) -> None:
    """Raise unless the control-OUT transfer is one this driver may send."""
    base = value & 0xFF
    if base == _VALUE_BUF_ENDACCESS:
        return
    if base != _VALUE_SET_REGISTER:
        raise MotionRefused(f"request wValue={value:#06x} is not allowed")
    if len(data) % 2:
        raise ValueError("register data must be (register, value) pairs")
    if value & 0x100:
        return  # registers 0x100-0x1FF: no motor or scan control there
    for reg, val in zip(data[0::2], data[1::2]):
        if reg == REG_MOVE and val:
            raise MotionRefused("write to reg 0x0F would start the motor")
        if reg == REG_SCAN and val & 0x01:
            raise MotionRefused("write to reg 0x01 would start a scan")


class UsbIo:
    def __init__(self, dev: usb.core.Device):
        self.dev = dev

    @classmethod
    def open(cls) -> "UsbIo":
        backend = usb.backend.libusb1.get_backend(
            find_library=libusb_package.find_library
        )
        dev = usb.core.find(
            idVendor=VENDOR_ID, idProduct=PRODUCT_ID, backend=backend
        )
        if dev is None:
            raise ScannerNotFound(
                f"no scanner {VENDOR_ID:04x}:{PRODUCT_ID:04x} on USB "
                "(powered off, asleep or unplugged)"
            )
        return cls(dev)

    def close(self) -> None:
        usb.util.dispose_resources(self.dev)

    def read_reg(self, reg: int, brequest: int = 0x04) -> int:
        """Read one ASIC register (0x000-0x1FF)."""
        if not 0 <= reg <= 0x1FF:
            raise ValueError(f"register out of range: {reg:#x}")
        reply = bytes(
            self.dev.ctrl_transfer(
                _IN,
                brequest,
                (reg & 0x100) | _VALUE_GET_REGISTER,
                ((reg & 0xFF) << 8) | 0x22,
                2,
                timeout=_TIMEOUT_MS,
            )
        )
        if len(reply) != 2 or reply[1] != _ACK:
            raise ProtocolError(f"reg {reg:#05x}: unexpected reply {reply.hex()}")
        return reply[0]

    def read_gpio(self, brequest: int = 0x0C) -> int:
        reply = bytes(
            self.dev.ctrl_transfer(
                _IN, brequest, _VALUE_GPIO_READ, _INDEX_GPIO, 1, timeout=_TIMEOUT_MS
            )
        )
        if len(reply) != 1:
            raise ProtocolError(f"gpio: unexpected reply {reply.hex()}")
        return reply[0]

    def control_out(self, value: int, index: int, data: bytes) -> None:
        """Send one vendor control-OUT transfer, after the motion guard."""
        check_no_motion(value, data)
        sent = self.dev.ctrl_transfer(
            _OUT, _BREQUEST_OUT, value, index, data, timeout=_TIMEOUT_MS
        )
        if sent != len(data):
            raise ProtocolError(f"short write: {sent} of {len(data)} bytes")
