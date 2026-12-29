# flex-piezoscanner

Raster scanning of a piezo XYZ stage on NI DSA cards (2 × PXIe-4461 = 4 AO + 4 AI)
through NI-DAQmx: 2D scans in any plane, Z stacks, find-surface, a live AO/AI
oscilloscope and a repeated-line mode for alignment. The app owns the cards and
serves the scanner to FLEX on port 29520.

## Install

From the FLEX checkout (`%LOCALAPPDATA%\flex\src` on a lab PC):

```powershell
pip install -e apps/flex-piezoscanner
```

```powershell
flex shortcuts --app piezoscanner
```

NI's own **NI-DAQmx driver** must be installed. Without it (or with *Use the
simulator* ticked) the app runs on a simulator that models the same cards, delays
and a sample with a focal plane; the status bar then says **SIMULATOR**.

## Run

```
flex-piezoscanner                # the window
flex-piezoscanner --sim          # the simulator
flex-piezoscanner --headless     # no window: serves until Ctrl+C
```

In FLEX's `flex.toml`:

```toml
[instruments.piezo]
driver = "flex.remote"
address = "tcp://localhost:29520"
```

A scan FLEX starts builds live in the window; FLEX saves it under
`<FLEX data root>\piezoscanner\<date>\`. While a FLEX run holds the scanner, the
window's controls are locked (Stop still works) and a badge names the run.

## Hardware setup

**Settings → Hardware…** (written to `%LOCALAPPDATA%\Levylab\PiezoScanner\config.yaml`):

| Tab | What |
|---|---|
| DAQ | Device names as NI MAX shows them (**Detect** lists them), sample rate (a native DSA rate), multi-card sync |
| Axes | Physical AO channel, stage profile and AO range (±10 V, or ±1 V for 10× finer resolution) for X / Y / Z and the spare **AUX** output; max slew (V/s) for every move and flyback; Z settle for stacks |
| Inputs | Every AI channel of the listed cards: on/off, name, range, DC/AC coupling |
| Profiles | Safe voltage window and linear calibration per stage: `position = offset + scale × volts`, in nm, µm, mm, deg or mrad |

Defaults: X = `PXI1Slot2/ao0`, Y = `PXI1Slot2/ao1`, Z = `PXI1Slot3/ao0`,
inputs on `PXI1Slot2/ai0…` — change to match your wiring.

## Using it

- **Units** (status bar, Ctrl+U): *Calibrated* shows and takes every position in
  each axis' profile unit; *Volts* shows raw output volts. The other system is
  always shown, muted, beside the stage readout. Controls, image axes, scope
  and locate plots all follow the switch.
- **Stage**: type a position into X/Y/Z and press Enter, use ±, or
  **Ctrl+arrows** / **Ctrl+PgUp/PgDn** to jog. Double-click an image to move there.
- **Scan region**: drag on empty image space to draw a new region, or move and
  resize the dashed box; hold **Shift** or **Ctrl** for a square. Middle-drag
  pans, the wheel zooms. Or type Center / Size. *Full range* = whole travel.
  The sidebar shows pixel size, samples per pixel and the estimated time, or
  why the scan can't run.
- **Angle** (XY): type it, or **Alt-drag along a feature** (a trench, a lattice
  row) to make the fast axis follow it. The image view then turns into the
  scan frame (axes X′, Y′): the region and the image stay upright rectangles,
  and the travel outline turns instead.
- **Mode**: *Raster* (acquire forward, flyback; robust), *Meander* (acquire
  both ways, about 2× faster; tune *Lag* until alternate lines line up) or
  *Step* (move, settle and integrate at every pixel; slow, no motion blur or
  lag; the time field becomes the per-pixel *Dwell*, *Settle* is per pixel).
- **Scan up / Scan down** start the scan from the bottom or the top of the
  region (F5 repeats the last direction, Esc stops).
- **Advanced** (fold under the scan settings): settle, overscan, lag, flyback
  slew (auto = config max) and *Z follows surface plane*.
- **Presets**: *Save* stores every scan setting (in volts, so they survive a
  units or calibration change) under a name in `presets.yaml` beside
  `config.yaml`; pick one to load it, *Delete* removes it. *File → Load
  settings from scan…* takes them from any saved scan. The last settings
  come back on restart.
- Every scan is saved automatically
  (`Documents\PiezoScanner\Scan_<date>_<time>.h5`; *File → Data folder…*).
- **Z stack** (XY plane): Z range + slices. The slider above the image
  browses slices; each slice is flushed to disk as it completes.
- **Live line**: repeats the fast-axis line at the current slow position;
  the Scope switches to *Line profile* — the tool for maximising a reflection
  signal while adjusting optics.
- **Scope** (bottom dock): *Rolling* (scrolling chart recorder), *Triggered*
  (each sweep starts on an edge of any channel so a repeating signal stands
  still, with averaging; e.g. trigger on `X cmd` rising through the scan
  centre) and *Line profile* (signal vs position along the line). `X/Y/Z cmd`
  are the commanded output voltages, delay-aligned with the inputs. Inputs on the left axis, commanded outputs on the right. The big
  readout is mean and σ of the first visible input. **Outputs** opens a strip
  to set every output (AUX included) while watching, and a **signal
  generator**: sine / triangle / square about the output's current value,
  checked against the slew limit and travel, returning to centre on stop.
- **Locate** (bottom dock):
  - *Locate* sweeps any axis and finds a feature of the chosen signal: peak,
    dip, steepest rise / fall (a surface edge) or a level crossing; *Refine*
    adds a fine sweep over ±10 % around the first hit. *Go to* approaches from
    below, cancelling piezo hysteresis.
  - *Optimize* sweeps the chosen axes in turn over a range that halves each
    iteration, parking on the optimum every time, e.g. maximise reflection
    in X, Y and Z.
  - *Plane*: locate the surface at three or more XY spots, *Add point* at
    each, *Fit*. With *Z follows surface plane* on, XY scans (and live line)
    move Z along that plane so a tilted sample stays in focus.
- **Level** (image toolbar) subtracts the best-fit plane from the displayed
  image (display only; files keep raw data).
- **File → Open scan…** reloads any `.h5`; **Export images (TSV)** writes the
  displayed slice per channel.

## How it works

- **The card plays the scan, not Python.** Each raster (or stack slice) is one
  hardware-timed run of a precomputed program on every AO and AI. Short programs
  are committed whole before the start trigger; long ones stream through a 4 s
  buffer. Live line and idle are regenerated by the card.
- **Both cards on one clock**: PXIe_Clk100 reference, the master's SyncPulse for
  the delta-sigma filters, one start trigger. The run report is under *Help → About*.
- **Converter delays removed.** The 4461's AI + AO group delay is read from the
  driver and every window is shifted by it, so *Lag* is only the stage's own.
- **Every sample counts.** Each pixel is the mean of all samples acquired across it.
- **Trajectories stay in range.** Every move and flyback is a quintic segment
  limited by *max slew* that cannot overshoot, so the whole program is checked
  against each axis' safe window before anything is played.
- **One owner.** One engine thread serializes everything on the hardware.

Files are HDF5: `/images/<channel>` (slices × rows × columns, NaN = not
acquired; row 0 = low end of the slow axis), `/stack_values`, and attributes
with the full scan spec, calibration, sample rate, converter delay, DAQ and
sync report, input settings and profiles.

## Notes

- **Stopping a scan** stops the hardware right away; the stage's exact
  position at that moment is read back from the driver.
- The PI profile's calibration (1 µm/V) is a placeholder; PSJ is 8 µm/V. An
  uncalibrated axis shows a warning in the status bar.
- Rotation and tilt following are an affine map of the whole trajectory, so
  every rotated or tilted path is still bounds-checked and slew-limited per
  axis before it runs. A rotated box whose overscan would leave the travel
  scans without overscan.
- **Not yet verified on the real chassis** (developed against the simulator
  and a fake driver): check the run report under *Help → About* on first use,
  and confirm the 4461 outputs hold their value between runs.
