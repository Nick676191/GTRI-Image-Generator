#!/usr/bin/env python3
"""
make_noise_jammer_iq.py
=======================

Generate a *simulated* continuous noise-jamming waveform as a Signal Hound
`.iq` + `.xml` pair that matches an existing radar `.iq/.xml` produced by
make_radar_iq.py, so it can be used as `jammer_iq` in the PPI config.

Matching is automatic: sample rate, center frequency, reference level,
scale factor, device fields and sample count are all read from the radar's
.xml, so the two files line up sample-for-sample.

The jamming signal is band-limited complex Gaussian noise:
  * centered on the radar center frequency (optionally offset),
  * bandwidth wide enough to cover the radar's LFM chirp (default 1.5x chirp),
  * constant average power (--jam-dbm), same dBm convention as make_radar_iq.py
    (10*log10(E[|IQ|^2]) in scaled volts),
  * continuous (no pulses), so it does not compress in the ph2 matched filter
    and should appear on the PPI as a radial strobe at the jammer azimuth.

Usage:
    python make_noise_jammer_iq.py --radar-xml out/radar_pri1000.xml \
        -o out/noise_jammer --chirp-mhz 5 --jam-dbm -20
    python make_noise_jammer_iq.py --radar-xml out/radar_pri1000.xml \
        -o out/noise_jammer --bw-mhz 8 --offset-mhz 0.5
"""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


# --------------------------------------------------------------------------- #
# Signal Hound XML helpers
# --------------------------------------------------------------------------- #
def read_radar_xml(xml_path: str) -> dict:
    root = ET.parse(xml_path).getroot()

    def get(tag, cast=str, default=None):
        el = root.find(tag)
        if el is None or el.text is None:
            if default is None:
                raise ValueError(f"{xml_path}: missing <{tag}>")
            return default
        return cast(el.text.strip())

    data_type = get("DataType", str, "Complex Short")
    if data_type != "Complex Short":
        raise ValueError(f"Only 'Complex Short' IQ is supported, radar file is '{data_type}'")

    return {
        "device": get("DeviceType", str, "SM200C"),
        "serial": get("SerialNumber", str, "0"),
        "ref_level": get("ReferenceLevel", float, 0.0),
        "center_hz": get("CenterFrequency", float),
        "sample_rate": get("SampleRate", float),
        "if_bw": get("IFBandwidth", float, 0.0),
        "scale_factor": get("ScaleFactor", float, 1.0),
        "sample_count": get("SampleCount", int),
    }


def write_xml(xml_path, iq_path, meta, preview, sample_count):
    def num(x):
        xf = float(x)
        return str(int(xf)) if xf.is_integer() else repr(xf)
    prev = ", ".join(f"{v:.4f}" for v in preview) + ", " if len(preview) else ""
    text = "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<SignalHoundIQFile Version="1.0">',
        f"    <DeviceType>{meta['device']}</DeviceType>",
        f"    <SerialNumber>{meta['serial']}</SerialNumber>",
        "    <DataType>Complex Short</DataType>",
        f"    <ReferenceLevel>{num(meta['ref_level'])}</ReferenceLevel>",
        f"    <CenterFrequency>{int(meta['center_hz'])}</CenterFrequency>",
        f"    <SampleRate>{int(meta['sample_rate'])}</SampleRate>",
        "    <Decimation>1</Decimation>",
        f"    <IFBandwidth>{int(meta['if_bw'])}</IFBandwidth>",
        f"    <ScaleFactor>{num(meta['scale_factor'])}</ScaleFactor>",
        f"    <IQFileName>{Path(iq_path).resolve()}</IQFileName>",
        f"    <EpochNanos>{int(datetime.now(tz=timezone.utc).timestamp() * 1e9)}</EpochNanos>",
        f"    <PreviewTrace>{prev}</PreviewTrace>",
        f"    <SampleCount>{int(sample_count)}</SampleCount>",
        "</SignalHoundIQFile>",
        "",
    ])
    Path(xml_path).write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Noise shaping
# --------------------------------------------------------------------------- #
def design_bandpass(fs, bw_hz, offset_hz, taps, power_lin):
    """Complex FIR: windowed-sinc lowpass of width bw_hz, shifted to offset_hz.

    Scaled so that unit-variance white complex noise in -> average power
    `power_lin` out (sum|h|^2 = power_lin).
    """
    if taps % 2 == 0:
        taps += 1
    n = np.arange(taps) - (taps - 1) / 2
    fc = (bw_hz / 2) / fs                          # cycles/sample
    h = 2 * fc * np.sinc(2 * fc * n) * np.blackman(taps)
    h = h.astype(complex) * np.exp(1j * 2 * np.pi * (offset_hz / fs) * n)
    h *= np.sqrt(power_lin / np.sum(np.abs(h) ** 2))
    return h


def generate(radar_xml, out_base, *, jam_dbm, bw_hz, offset_hz, floor_dbm,
             taps, seed, chunk, verbose=True):
    meta = read_radar_xml(radar_xml)
    fs = meta["sample_rate"]
    total = meta["sample_count"]
    sf = meta["scale_factor"]
    to_counts = 32768.0 / sf

    if bw_hz + 2 * abs(offset_hz) >= 0.95 * fs:
        raise ValueError(
            f"Jammer band ({bw_hz/1e6:g} MHz, offset {offset_hz/1e6:g} MHz) does not fit "
            f"inside the radar sample rate ({fs/1e6:g} MHz).")

    rng = np.random.default_rng(seed)
    h = design_bandpass(fs, bw_hz, offset_hz, taps, 10.0 ** (jam_dbm / 10.0))
    L = h.size
    floor_sigma = None if floor_dbm is None else np.sqrt(10.0 ** (floor_dbm / 10.0) / 2.0)

    def white(n):  # unit-variance complex Gaussian
        return (rng.standard_normal(n) + 1j * rng.standard_normal(n)) / np.sqrt(2.0)

    iq_path = str(out_base) + ".iq"
    xml_path = str(out_base) + ".xml"
    Path(iq_path).parent.mkdir(parents=True, exist_ok=True)

    H_cache = {}
    hist = white(L - 1)                 # prime the filter so there is no start-up transient
    written = clipped = 0
    pwr_acc = 0.0

    with open(iq_path, "wb") as fo:
        while written < total:
            n = min(chunk, total - written)
            x = white(n)
            seg = np.concatenate([hist, x])
            nfft = 1 << int(np.ceil(np.log2(seg.size)))
            if nfft not in H_cache:
                H_cache[nfft] = np.fft.fft(h, nfft)
            y = np.fft.ifft(np.fft.fft(seg, nfft) * H_cache[nfft])[L - 1:L - 1 + n]
            hist = seg[-(L - 1):]

            if floor_sigma is not None:
                y = y + (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * floor_sigma

            pwr_acc += float(np.sum(np.abs(y) ** 2))
            I = np.rint(y.real * to_counts)
            Q = np.rint(y.imag * to_counts)
            clipped += int(np.count_nonzero((np.abs(I) > 32767) | (np.abs(Q) > 32767)))
            inter = np.empty(2 * n, dtype="<i2")
            inter[0::2] = np.clip(I, -32768, 32767)
            inter[1::2] = np.clip(Q, -32768, 32767)
            inter.tofile(fo)
            written += n

    measured_dbm = 10 * np.log10(pwr_acc / written)
    preview = (measured_dbm + rng.standard_normal(1025) * 0.5).tolist()
    write_xml(xml_path, iq_path, meta, preview, written)

    if verbose:
        print(f"[generated] {iq_path}")
        print(f"    {written:,} samples ({written*4:,} bytes) @ {fs/1e6:g} MHz "
              f"= {written/fs*1e3:.1f} ms  (matches radar SampleCount {total:,})")
        print(f"    noise jammer: BW={bw_hz/1e6:g} MHz  offset={offset_hz/1e6:g} MHz  "
              f"target={jam_dbm:g} dBm  measured={measured_dbm:.2f} dBm")
        if floor_dbm is not None:
            print(f"    receiver floor added: {floor_dbm:g} dBm")
        print(f"    center={meta['center_hz']/1e9:g} GHz  Ref={meta['ref_level']:g}  "
              f"ScaleFactor={sf:g}")
        if clipped:
            print(f"    WARNING: {clipped:,} samples clipped ({100*clipped/written:.3f}%). "
                  f"Lower --jam-dbm.")
        print(f"    -> {xml_path}")
    return iq_path, xml_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate a noise-jammer .iq/.xml matching a radar file.")
    ap.add_argument("--radar-xml", required=True, help="Radar .xml from make_radar_iq.py")
    ap.add_argument("-o", "--output", required=True, help="Output basename (no extension).")
    ap.add_argument("--jam-dbm", type=float, default=-20.0,
                    help="Average jammer power, dBm (same convention as make_radar_iq.py).")
    ap.add_argument("--chirp-mhz", type=float, default=2.0,
                    help="Radar chirp bandwidth; jammer BW defaults to bw-factor x this.")
    ap.add_argument("--bw-factor", type=float, default=1.5)
    ap.add_argument("--bw-mhz", type=float, default=None, help="Explicit jammer bandwidth (overrides chirp).")
    ap.add_argument("--offset-mhz", type=float, default=0.0, help="Jammer center offset from radar center.")
    ap.add_argument("--floor-dbm", type=float, default=None,
                    help="Optionally add a white receiver noise floor, e.g. -58.")
    ap.add_argument("--taps", type=int, default=257)
    ap.add_argument("--seed", type=int, default=5678)
    ap.add_argument("--chunk", type=int, default=1 << 20, help="Samples per processing chunk.")
    args = ap.parse_args(argv)

    bw_hz = (args.bw_mhz if args.bw_mhz is not None else args.chirp_mhz * args.bw_factor) * 1e6
    generate(args.radar_xml, args.output, jam_dbm=args.jam_dbm, bw_hz=bw_hz,
             offset_hz=args.offset_mhz * 1e6, floor_dbm=args.floor_dbm,
             taps=args.taps, seed=args.seed, chunk=args.chunk)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
