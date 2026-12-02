# The pulse shaper

The station's pulse shaper (driver `pulse_shaper`, usually named `shaper`) is a
4f shaper: a grating spreads the pulse's spectrum across a dual-mask SLM of 640
stripes, each stripe acting on a narrow band of wavelengths, and a
spectrometer measures the result. It can change the spectral **intensity**
(which wavelengths pass, and how much) and the spectral **phase** (dispersion,
and so the pulse's duration and shape in time).

## Before shaping

Call `coverage()` first, through `read_operation`. It tells you:

- `stripes.nm`: the wavelengths the SLM covers at all;
- `calibrated_nm`: where the phase calibration was measured. Outside it the
  shaper still acts, but less accurately;
- `light_nm`: where the laser has light right now.

A request outside `light_nm` has nothing to act on. Say so instead of
submitting a run: "there is no light at 680 nm; the spectrum spans 720-870 nm".

## Translating a request

Requests about the spectrum are about **intensity transmission**, a number
from 0 (blocked) to 1 (passed) at each wavelength. Use `apply_transmission`,
which takes a profile in wavelength and handles the stripes, the calibration
and the square root between intensity and field. Do not use `apply_shape`
for this: it takes field amplitude per stripe, and getting the square root
wrong makes every Gaussian too narrow.

| Request | What to send |
|---|---|
| "Filter out everything below 700 nm" | `wavelengths_nm=[400, 699.9, 700, 1200]`, `transmission=[0, 0, 1, 1]`: the points cover every stripe, so `outside` does not matter |
| "Pass only 780-820 nm" | `[779.9, 780, 820, 820.1]`, `[0, 1, 1, 0]`, `outside=0` |
| "A Gaussian transmission around 800 nm, 20 nm wide" | sample `exp(-4 ln2 (λ-800)²/20²)` every 1 nm over 800 ± 40 nm, `outside=0`; the width is FWHM in intensity unless the user says otherwise |
| "Notch out 795 nm, 5 nm wide" | a dip to 0 between 792.5 and 797.5 nm, 1 elsewhere, `outside=1` |
| "Add 500 fs² of GDD" | `apply_phase(gdd=500)`, or `gdd=500` with `apply_transmission` to keep a filter |

Ask before guessing when a request is ambiguous:

- **Mask or result?** "A Gaussian around 680 nm" can mean a Gaussian
  transmission (what the shaper applies) or a Gaussian output spectrum (the
  input spectrum times the transmission). The two differ unless the input is
  flat. For an output target, use the closed-loop routine in the app's
  `run_shape` with `mode="output"`, or ask the user to use the app.
- **Widths.** FWHM unless stated; in intensity, not field.
- **Edges.** A stripe covers about 0.7 nm, and the spectrometer blurs over a
  few nm, so an edge cannot be sharper than that.

## Checking the result

Always measure, and report what was achieved, not only that the run
finished. In a run script, `apply_and_verify` applies a profile and compares
the transmission measured with the spectrometer against the request:

```python
from flex_pulse_shaper.procedures import apply_and_verify


def run(station, cut_nm=700.0):
    return apply_and_verify(station.shaper, [400, cut_nm - 0.1, cut_nm, 1200], [0, 0, 1, 1])
```

It returns `comparison` (requested and measured transmission in 5 nm bins
where there is light), `rms_error`, and the warnings of `apply_transmission`.
Report the warnings to the user. `measure()` gives the spectrum itself,
compact, with its peak, centroid and widths.

## Limits

- The phase may change by at most π between neighbouring stripes; a phase
  that does more is refused. Above about 0.5 rad per stripe the shaper starts
  losing light.
- Leaving the shaper: the station's safe state switches the SLM off (all
  stripes 0, which is not the same as full transmission). To leave the light
  unshaped, apply full transmission instead.
- Free-form formulas are not accepted through the station; compute the
  profile in the script and send numbers.
