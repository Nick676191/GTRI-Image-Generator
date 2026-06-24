# Simulated pulsed-radar `.iq`/`.xml` (works with the PPI / iqtools pipeline)

`sim_xband_360scan_pulsed_lfm.iq` + `.xml` is a synthetic radar **transmit**
waveform built to pass cleanly through `ph1` (pulse detection) and `ph2`
(matched filter), so `ph3` can render a PPI. It is deliberately different from the
supplied `s1_pulsed_with_fm` reference.

| Parameter | This file | Working `s1_pulsed_with_fm` |
|---|---|---|
| Pulse width | 40 µs | 250 µs |
| PRI | 1000 µs (1 kHz PRF) | 1000 µs |
| Duty cycle | 4% | 25% |
| Intra-pulse | 20 MHz LFM chirp | ~3 MHz LFM |
| Peak power | −12 dBm | −20.8 dBm |
| Center freq | 3.0 GHz | 1.5 GHz |
| Sample rate | 200 MHz | 200 MHz |
| Scan | full **360°** (240 pulses, 240 ms) | 75° |
| Device | SM200C, SN 70100007 | SM200C, SN 70100004 |

## Why it works (the rules the pipeline enforces)

* **Starts below trigger** — a 200 µs noise-only lead-in, so `ph1`'s detector has
  an initial "off" reference.
* **Pulses clear the −30 dBm trigger** — peaks at −12 dBm over a ~−58 dBm floor, so
  4% of samples sit above the trigger (vs **0%** in the 10 MHz sweep that crashed).
* **PRI in the dwell window** — 1000 µs sits inside `min/max_dwell_length_us`
  (950–1050), so every pulse becomes its own dwell and `ph1` writes the
  `max pri(us)` attribute that `ph2` reads.
* **Pulsed, not continuous** — 4% duty cycle gives `ph1` discrete pulses to measure
  PW/PRI and group into azimuth dwells (`floor(t/az_stare_time_us)*3°`).
* **LFM chirp** — 20 MHz linear FM gives `ph2`'s matched filter a sharp compression
  peak.

Validated here through the real `ph1`→`ph2`: dwells form across azimuths 0°, 3°,
6° … the matched filter runs on every dwell, and `output/returns.csv` is produced
with no `KeyError: 'max pri(us)'`.

## Run it

Use it exactly like the working file — point `config.json` at it and run the phases:

```jsonc
"files": {
    "radar_iq":  "example-data/sim_xband_360scan_pulsed_lfm.iq",
    "jammer_iq": "example-data/sim_xband_360scan_pulsed_lfm.iq",
    ...
}
```

```bash
python run.py ph1 --config config.json
python run.py ph2 --config config.json
python run.py ph3 --config config.json
```

The scenario block in `config.json` places a skin return (range 100 km, az 0°) and
a jammer (range 50 km, az 45°); the full 360° scan illuminates both, so the PPI
shows returns at those bearings.

## Make variants — `make_radar_iq.py`

```bash
# defaults = the file above
python make_radar_iq.py -o out/sim_scan

# a shorter, narrow-pulse, half-scan variant at 9.4 GHz
python make_radar_iq.py -o out/sim_xband \
    --scan-deg 180 --pw-us 10 --chirp-mhz 40 --pulse-dbm -8 --center-hz 9400000000
```

Key flags: `--scan-deg`, `--pw-us`, `--pri-us`, `--chirp-mhz`, `--pulse-dbm`,
`--noise-dbm`, `--center-hz`, `--sample-rate`, `--ref-level`, `--scale-factor`,
`--device`, `--serial`, `--seed`.

Keep `--pri-us` inside the config's dwell window (≈950–1050 µs) and
`--pulse-dbm` above `trigger_level_dBm` (default −30) or `ph1` won't form dwells.
Check any file before running the pipeline with the converter's QC:

```bash
python sigmf_to_iq.py whatever.sigmf-meta -o out/x --qc   # for SigMF inputs
```
