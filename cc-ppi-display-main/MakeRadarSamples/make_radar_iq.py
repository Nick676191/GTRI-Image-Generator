#!/usr/bin/env python3
"""
make_radar_iq.py
================

Generate a *simulated* pulsed-radar transmit waveform as a Signal Hound
`.iq` + `.xml` pair that the PPI / iqtools pipeline (ph1 -> ph2 -> ph3) can
process end to end.

What the pipeline needs (learned from the ph1 code) and how this satisfies it:
  * Recording must START below the detection trigger  -> a noise-only lead-in.
  * Pulses = contiguous samples ABOVE trigger_level_dBm (-30) -> strong pulses.
  * Pulses spaced at a PRI inside the dwell window (min/max_dwell_length_us,
    950-1050 us) so each pulse becomes its own dwell -> PRI = 1000 us.
  * A rotating beam: azimuth = floor(t_us / az_stare_time_us) * az_block_size.
    With az_stare_time_us=2000 and 3 deg/block, a full 360 deg scan needs
    120 blocks * 2000 us = 240 ms.
  * Good pulse-compression behavior for the ph2 matched filter -> intra-pulse
    linear FM (LFM) chirp.

The output is the radar's transmit pulse train; ph1 synthesizes the skin/jammer
returns (range delay, RCS, antenna pattern) from it.

Defaults below describe a wideband X-band-style surveillance radar doing a full
360 deg scan, deliberately DIFFERENT from the supplied s1_pulsed_with_fm
reference (which is 250 us pulses, ~3 MHz chirp, 1.5 GHz, 75 deg of scan).

Usage:
    python make_radar_iq.py -o out/sim_scan
    python make_radar_iq.py -o out/sim_scan --scan-deg 360 --pw-us 40 \
        --chirp-mhz 20 --pulse-dbm -12 --center-hz 3000000000
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


@dataclass
class RadarSpec:
    """All tunable parameters for the simulated radar waveform.

    Constraints to keep it pipeline-compatible:
      * pri_us must sit inside the config dwell window (~950-1050 us)
      * pulse_dbm must exceed trigger_level_dBm (default -30) by a clear margin
    """
    sample_rate: float = 15000000
    center_hz: float = 3_000_000_000
    ref_level_dbm: float = 0.0
    scale_factor: float = 1.0
    if_bw: float = 160e6
    device: str = "SM200C"
    serial: str = "70100007"
    pri_us: float = 1000.0
    pw_us: float = 40.0
    chirp_mhz: float = 2
    pulse_dbm: float = -12.0
    noise_dbm: float = -58.0
    scan_deg: float = 360.0
    az_stare_us: float = 2000.0
    az_block_deg: float = 3.0
    guard_us: float = 200.0
    seed: int = 1234


def _epoch_nanos_now() -> int:
    return int(datetime.now(tz=timezone.utc).timestamp() * 1e9)


def _xml(path_iq, *, device, serial, ref_level, center_hz, sample_rate,
         if_bw, scale_factor, epoch_nanos, preview, sample_count) -> str:
    def num(x):
        xf = float(x)
        return str(int(xf)) if xf.is_integer() else repr(xf)
    prev = ", ".join(f"{v:.4f}" for v in preview) + ", " if len(preview) else ""
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<SignalHoundIQFile Version="1.0">',
        f"    <DeviceType>{device}</DeviceType>",
        f"    <SerialNumber>{serial}</SerialNumber>",
        "    <DataType>Complex Short</DataType>",
        f"    <ReferenceLevel>{num(ref_level)}</ReferenceLevel>",
        f"    <CenterFrequency>{int(center_hz)}</CenterFrequency>",
        f"    <SampleRate>{int(sample_rate)}</SampleRate>",
        "    <Decimation>1</Decimation>",
        f"    <IFBandwidth>{int(if_bw)}</IFBandwidth>",
        f"    <ScaleFactor>{num(scale_factor)}</ScaleFactor>",
        f"    <IQFileName>{Path(path_iq).resolve()}</IQFileName>",
        f"    <EpochNanos>{int(epoch_nanos)}</EpochNanos>",
        f"    <PreviewTrace>{prev}</PreviewTrace>",
        f"    <SampleCount>{int(sample_count)}</SampleCount>",
        "</SignalHoundIQFile>",
        "",
    ])


def generate(out_base: str, spec: "RadarSpec | None" = None, verbose: bool = True):
    """Stream a pulsed-LFM transmit waveform to <out_base>.iq and write <out_base>.xml."""
    if spec is None:
        spec = RadarSpec()
    rng = np.random.default_rng(spec.seed)
    sample_rate = spec.sample_rate
    dt = 1.0 / sample_rate

    pri_n = int(round(spec.pri_us * 1e-6 * sample_rate))
    pw_n = int(round(spec.pw_us * 1e-6 * sample_rate))
    guard_n = int(round(spec.guard_us * 1e-6 * sample_rate))

    # Number of pulses to cover the requested scan: each az block lasts az_stare_us
    # and the beam advances az_block_deg; one PRI per pulse.
    blocks = int(round(spec.scan_deg / spec.az_block_deg))
    total_us = blocks * spec.az_stare_us
    num_pulses = int(round(total_us / spec.pri_us))

    # Amplitudes in *scaled volts*; convert to raw counts via raw = scaled/SF*32768.
    pulse_amp_scaled = 10.0 ** (spec.pulse_dbm / 20.0)       # peak |IQ| (volts) for a CW tone
    # complex-gaussian per-component sigma so that 10*log10(E[I^2+Q^2]) = noise_dbm
    noise_sigma_scaled = np.sqrt(10.0 ** (spec.noise_dbm / 10.0) / 2.0)
    to_counts = 32768.0 / spec.scale_factor

    # LFM chirp template (one pulse): sweep -B/2 -> +B/2 across the pulse.
    B = spec.chirp_mhz * 1e6
    tt = np.arange(pw_n) * dt
    k = B / (pw_n * dt)                                       # chirp rate (Hz/s)
    chirp = np.exp(1j * 2 * np.pi * (-B / 2 * tt + 0.5 * k * tt * tt))
    pulse_iq = (pulse_amp_scaled * chirp)                     # scaled volts

    iq_path = str(out_base) + ".iq"
    xml_path = str(out_base) + ".xml"
    Path(iq_path).parent.mkdir(parents=True, exist_ok=True)

    def quantize(block_complex):
        I = np.clip(np.rint(block_complex.real * to_counts), -32768, 32767).astype("<i2")
        Q = np.clip(np.rint(block_complex.imag * to_counts), -32768, 32767).astype("<i2")
        inter = np.empty(I.size * 2, dtype="<i2")
        inter[0::2] = I
        inter[1::2] = Q
        return inter

    written = 0
    with open(iq_path, "wb") as fo:
        # lead-in guard: noise only (ensures the file starts below trigger)
        if guard_n:
            g = (rng.standard_normal(guard_n) + 1j * rng.standard_normal(guard_n)) * noise_sigma_scaled
            quantize(g).tofile(fo)
            written += guard_n
        # one PRI per pulse: pulse at the front, noise filling the rest
        for _ in range(num_pulses):
            block = (rng.standard_normal(pri_n) + 1j * rng.standard_normal(pri_n)) * noise_sigma_scaled
            block[:pw_n] += pulse_iq
            quantize(block).tofile(fo)
            written += pri_n

    # Build a plausible 1025-point preview trace (flat noise floor, in dBm).
    preview = (spec.noise_dbm + rng.standard_normal(1025) * 0.5).tolist()

    Path(xml_path).write_text(_xml(
        iq_path, device=spec.device, serial=spec.serial, ref_level=spec.ref_level_dbm,
        center_hz=spec.center_hz, sample_rate=sample_rate, if_bw=spec.if_bw,
        scale_factor=spec.scale_factor, epoch_nanos=_epoch_nanos_now(),
        preview=preview, sample_count=written), encoding="utf-8")

    if verbose:
        duty = spec.pw_us / spec.pri_us * 100
        print(f"[generated] {iq_path}")
        print(f"    {written:,} samples ({written*4:,} bytes)  @ {sample_rate/1e6:g} MHz  "
              f"= {written*dt*1e3:.1f} ms")
        print(f"    pulses: {num_pulses}  PW={spec.pw_us:g}us  PRI={spec.pri_us:g}us  "
              f"duty={duty:.1f}%  LFM={spec.chirp_mhz:g}MHz")
        print(f"    peak={spec.pulse_dbm:g} dBm  noise~{spec.noise_dbm:g} dBm  "
              f"(trigger -30 dBm sits between)")
        print(f"    scan={spec.scan_deg:g} deg  center={spec.center_hz/1e9:g} GHz  "
              f"Ref={spec.ref_level_dbm:g}  ScaleFactor={spec.scale_factor:g}")
        print(f"    -> {xml_path}")
    return iq_path, xml_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate a simulated pulsed-LFM radar .iq/.xml.")
    ap.add_argument("-o", "--output", required=True, help="Output basename (no extension).")
    ap.add_argument("--sample-rate", type=float, default=200e6)
    ap.add_argument("--center-hz", type=float, default=3_000_000_000)
    ap.add_argument("--ref-level", type=float, default=0.0)
    ap.add_argument("--scale-factor", type=float, default=1.0)
    ap.add_argument("--device", default="SM200C")
    ap.add_argument("--serial", default="70100007")
    ap.add_argument("--pri-us", type=float, default=1000.0)
    ap.add_argument("--pw-us", type=float, default=40.0)
    ap.add_argument("--chirp-mhz", type=float, default=20.0)
    ap.add_argument("--pulse-dbm", type=float, default=-12.0)
    ap.add_argument("--noise-dbm", type=float, default=-58.0)
    ap.add_argument("--scan-deg", type=float, default=360.0)
    ap.add_argument("--seed", type=int, default=1234)
    args = ap.parse_args(argv)

    spec = RadarSpec(
        sample_rate=args.sample_rate, center_hz=args.center_hz,
        ref_level_dbm=args.ref_level, scale_factor=args.scale_factor,
        device=args.device, serial=args.serial, pri_us=args.pri_us,
        pw_us=args.pw_us, chirp_mhz=args.chirp_mhz, pulse_dbm=args.pulse_dbm,
        noise_dbm=args.noise_dbm, scan_deg=args.scan_deg, seed=args.seed)
    generate(args.output, spec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
