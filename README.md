# of135

Work towards an open driver for the Plustek OpticFilm 135 film scanner
(USB `07b3:1422`), written on macOS with Python, pyusb and libusb.

**State: start-up and holder load work on the scanner; the scan is written
but has not been run on it.** The code starts the scanner the way Plustek's
driver does when its application opens and loads the film holder (both checked
on one unit and against recordings of the vendor application). The calibration
and the scan itself repeat the vendor's session transfer for transfer and
compute the same gain and offset codes and shading tables from the recorded
data, but so far only against two recordings, not on the scanner.

A scan is one pass over the whole holder at 3600 dpi, 48 bit. It gives
`pass.raw` (1.1 GB, the data as the scanner sends it) and six TIFF files, one
per window of the holder, with the raw linear values: no tone curve, and a
negative stays a negative.

## Use

```bash
uv venv .venv && uv pip install --python .venv/bin/python pyusb libusb-package
.venv/bin/python -m of135 status   # read-only
.venv/bin/python -m of135 init     # start-up registers, no motion
.venv/bin/python -m of135 start    # the vendor's cold start; moves the holder if one is in
.venv/bin/python -m of135 load     # after start: waits for the holder to be pushed in, loads it
.venv/bin/python -m of135 calibrate  # after load: front-end calibration only, nothing moves
.venv/bin/python -m of135 scan     # after load: calibration, pass, holder back, pictures (untested)
.venv/bin/python -m of135 frames local/scans/<time>/pass.raw   # cut a stored pass again, no scanner
.venv/bin/python -m unittest discover -s tests
```

Quit Plustek's QuickScan Plus first. `init` and `start` only write to a scanner
that was just switched on.

## Contents

- `of135/usbio.py`: USB transport and the motion guard
- `of135/init.py`, `of135/tables.py`: start-up sequence and register tables
- `of135/sequence.py`: what the sequences share: replies checked against the
  recordings, motor start with limits, motor stop
- `of135/start.py`, `of135/motor_tables.py`: the vendor's cold start with its
  start-up move
- `of135/load.py`: the vendor's holder load
- `of135/afe.py`: gain and offset codes of the analog front end from measured
  levels
- `of135/shading.py`: shading tables from the dark and white lines
- `of135/session.py`: every transfer of a vendor scan session after the holder
  load, checked against two traces
- `of135/calibrate.py`, `of135/scan.py`: that session as sequences that read the
  scanner's answers: calibration, shading, pass, return of the holder; not yet
  run on the scanner
- `of135/frames.py`, `of135/tiff.py`: the windows of the holder cut out of a
  pass and written as 16-bit TIFF
- `of135/__main__.py`: the commands
- `tests/`: every sequence compared with the vendor traces (`trace_io.py` plays a
  recording back in place of the scanner); guard tests
- `tools/vendor_config.py`: decodes the vendor's per-model config file
- `tools/regdump.py`: compares register dumps written by the vendor driver
- `tools/usbtrace/`: records the USB traffic of Plustek's own application on macOS
- `tools/ghidra/DecompileByName.java`: Ghidra script that writes chosen functions
  of the vendor driver out as C (run with `analyzeHeadless`)
- `tools/tracelog.py`: prints such a recording as scanner operations
- `tools/scandata.py`: turns the image data of a recording into a picture
  (needs numpy and Pillow)
- `captures/`: register dumps and USB traces of the vendor application (start with
  and without a holder, two scans, a restart after the holder was pulled out)
- `docs/protocol.md`: what is known about the protocol, with the source of each fact

## Related work

- [cgillinger/opticfilm135i-linux](https://github.com/cgillinger/opticfilm135i-linux):
  driver for the OpticFilm 135i, same chip family and wire protocol
- [jboneng/pyopticfilm](https://github.com/jboneng/pyopticfilm): PyUSB driver for
  other OpticFilm models
