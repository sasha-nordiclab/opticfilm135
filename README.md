# of135

Work towards an open driver for the Plustek OpticFilm 135 film scanner
(USB `07b3:1422`), written on macOS with Python, pyusb and libusb.

**State: experimental.** One whole session (start, holder load, scan, eject)
has been run on one scanner, once, on 2026-12-07, and gave six pictures of a
strip of negatives. Every step repeats what Plustek's own driver sends, transfer
for transfer, and is tested against recordings of the vendor application; the
exceptions are the step size of the motor during the pass, the white level of
the calibration and the exposure of the pass (see "A session").

This is not a finished scanning program. It runs the scanner's motor without
the maker's software; a fault could leave the holder stuck or strain the
transport. Use it at your own risk. The project is not affiliated with Plustek.

## What it does

- one scan mode: a pass over the whole holder at 3600 dpi, 48-bit colour,
  about 7 minutes (3.5 with `--exposure 1`) plus 15 s for the holder to come
  back
- `scan --dpi 300|600|900|1200|1800`: a faster pass with fewer lines (17 s at
  300 dpi and `--exposure 1`), for a quick look at a strip. Written from the
  arithmetic of Plustek's driver; not yet run on the scanner
- `pass.raw` (1.1 GB, the data as the scanner sends it) and six 16-bit TIFF
  files, one per window of the holder, about 5100 x 3490 pixels each
- the pictures hold the raw linear values: no tone curve, no colour
  management, and a negative stays a negative; `tools/positive.py` makes
  positives of a stored pass (a first version, tried on one strip)

Not done: single frames, the slide holder (untested),
a second scan without loading the holder again, a SANE
or ICA backend.

## Requirements

- macOS (written and tested there; nothing else was tried)
- Python 3.11 or newer; the driver itself needs only pyusb and libusb
- Plustek's QuickScan Plus must not be running; it does not have to be
  installed

## Install

```bash
uv venv .venv && uv pip install --python .venv/bin/python pyusb libusb-package
```

## A session

The commands must follow each other in this order. Each one first reads the
scanner's state and sends nothing if it is not the state the step was tested
from.

```bash
.venv/bin/python -m of135 status   # read-only, any time
.venv/bin/python -m of135 start    # scanner just switched on; brings the holder to the slot if one is in
.venv/bin/python -m of135 load     # waits for the holder to be pushed in, then draws it in
.venv/bin/python -m of135 scan     # calibration, pass, holder back; writes local/scans/<time>/; then the holder comes out and the scanner goes to standby
```

`scan` makes the pass in quarter steps instead of the vendor's half steps: the
motor is quieter. Plustek's driver does not do this; it has been run on the
scanner once and gave the same frames at the same places. `scan --half-steps`
makes the pass as the vendor does.

`scan` also keeps the white lines of its calibration below full scale, so that
the scanner evens out the light across the film (Plustek's levels leave a fall
of 4 to 7 % towards the edges, and the balance of the channels differs by a few
per cent from scan to scan). Plustek's driver does not do this. Run twice on
one strip, once each way round: the two scans agree within 1 % from edge to
edge and in all three channels. It also leaves out the black level Plustek's driver
adds after its dark lines (about 1100 counts in the pictures, uneven across
the film); that part has not been run yet. `scan --vendor-levels` calibrates
as the vendor does.

`scan` gives every line of the pass twice the exposure of Plustek's pass, with
the arithmetic of Plustek's driver for its multi-exposure mode: 13 to 18 % less
noise in the dense parts of a negative (no change in the thin parts, where the
grain of the film is what shows), and a pass of 7 minutes. This is for
negatives: film that lets through more than about half of the open light is
cut off. `scan --exposure 1` makes the pass in 3.5 minutes with the vendor's
exposure; 3 and 4 have not been run.

`scan --open-light` is for a pass over an empty holder: open light is brought
to three quarters of full scale instead of above it (Plustek's levels cut it
off), which shows the light and every pixel of the sensor as they are. Run
once.

`scan` ends with the `quit` step when the scan went well. `scan --keep` leaves
the holder inside; `quit` then brings it out.

Or all of it in one go, with the scanner just switched on:

```bash
.venv/bin/python -m of135 session  # start, load (push the holder in when asked), scan, quit
```

Switch the scanner off and on before the next `start`: the start-up registers
sent to a scanner that is already initialised can run the motor on their own
(Plustek's application has the same fault).

Other commands:

```bash
.venv/bin/python -m of135 init       # start-up registers only, no motion
.venv/bin/python -m of135 calibrate  # after load: front-end calibration only, nothing moves; no scan can follow it
.venv/bin/python -m of135 frames local/scans/<time>/pass.raw   # cut a stored pass again, no scanner
.venv/bin/python -m unittest discover -s tests
```

If a command stops with a message, read it, look at the scanner, and switch the
scanner off and on before trying again.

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
  scanner's answers: calibration, shading, pass, return of the holder
- `of135/quit.py`: what the vendor does on quit after a scan (one holder move,
  standby)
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
- `tools/positive.py`: turns the stored pass of a colour negative into
  positive pictures: orange mask out, colours balanced, brightness set, 16-bit
  sRGB TIFF and a small preview (needs numpy and Pillow)
- `captures/`: register dumps and USB traces of the vendor application (start with
  and without a holder, two scans, a restart after the holder was pulled out)
- `docs/protocol.md`: what is known about the protocol, with the source of each fact

## Related work

- [cgillinger/opticfilm135i-linux](https://github.com/cgillinger/opticfilm135i-linux):
  driver for the OpticFilm 135i, same chip family and wire protocol
- [jboneng/pyopticfilm](https://github.com/jboneng/pyopticfilm): PyUSB driver for
  other OpticFilm models

## Licence

MIT, see `LICENSE`. The recordings in `captures/` are logs of what Plustek's
application sent to the author's scanner.
