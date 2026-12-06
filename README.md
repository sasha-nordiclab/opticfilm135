# of135

Work towards an open driver for the Plustek OpticFilm 135 film scanner
(USB `07b3:1422`), written on macOS with Python, pyusb and libusb.

**State: start-up only.** The code reads the scanner's status registers and
writes the start-up register block exactly as Plustek's driver does (both checked
on one unit). It cannot scan or move the film holder: writes that would start
the motor or a scan are refused in code.

## Use

```bash
uv venv .venv && uv pip install --python .venv/bin/python pyusb libusb-package
.venv/bin/python -m of135 status   # read-only
.venv/bin/python -m of135 init     # start-up registers, no motion
.venv/bin/python -m unittest discover -s tests
```

Quit Plustek's QuickScan Plus first.

## Contents

- `of135/usbio.py`: USB transport and the motion guard
- `of135/init.py`, `of135/tables.py`: start-up sequence and register tables
- `of135/__main__.py`: `status` and `init` commands
- `tests/`: init block compared with the vendor trace; guard tests
- `tools/vendor_config.py`: decodes the vendor's per-model config file
- `tools/regdump.py`: compares register dumps written by the vendor driver
- `tools/usbtrace/`: records the USB traffic of Plustek's own application on macOS
- `tools/tracelog.py`: prints such a recording as scanner operations
- `captures/`: register dumps and a full USB trace of a vendor scan
- `docs/protocol.md`: what is known about the protocol, with the source of each fact

## Related work

- [cgillinger/opticfilm135i-linux](https://github.com/cgillinger/opticfilm135i-linux):
  driver for the OpticFilm 135i, same chip family and wire protocol
- [jboneng/pyopticfilm](https://github.com/jboneng/pyopticfilm): PyUSB driver for
  other OpticFilm models
