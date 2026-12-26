"""Windowed tray analysis. g denotes 9.80665 m/s²; gyro input in degrees/s."""

import numpy as np
from scipy.signal import find_peaks

G = 9.80665


def harmonic_pair_base(halves, frequencies, dominant_hz):
    """Confirm a 1:2 pair independently in both half-window power spectra."""
    resolution = frequencies[1] - frequencies[0]
    passband = (frequencies >= 5) & (frequencies <= 400)
    for base in (dominant_hz, dominant_hz / 2):
        if base <= 4 * resolution or 2 * base + 2 * resolution > min(
            400, frequencies[-1]
        ):
            continue
        estimates = []
        for power in halves:
            total = power[passband].sum()
            if total <= 0:
                break
            shares = []
            for order in (1, 2):
                band = abs(frequencies - order * base) <= 2 * resolution
                shares.append(power[band].sum() / total)
                estimates.append(frequencies[band][np.argmax(power[band])] / order)
            if min(shares) < 0.20 or sum(shares) < 0.85:
                break
        else:
            if max(estimates) - min(estimates) <= 1.5 * resolution:
                return float(np.median(estimates))
    return None


def signature(acc_g, gyro_dps, fs, calibration):
    acc = np.asarray(acc_g, dtype=float)
    if (
        not np.isfinite(fs)
        or fs <= 0
        or acc.ndim != 2
        or acc.shape[1] != 3
        or len(acc) < 128
        or not np.isfinite(acc).all()
    ):
        raise ValueError("invalid IMU window")
    n = len(acc)
    mean = acc.mean(axis=0)
    ac = acc - mean
    rms = lambda a: np.sqrt(np.mean(a * a, axis=0))
    out = {
        "mean_sensor_g": mean.tolist(),
        "sensor_ac_rms_g": rms(ac).tolist(),
        "vector_ac_rms_g": float(np.linalg.norm(rms(ac))),
        "sample_hz": fs,
        "samples": n,
    }
    if gyro_dps is not None:
        gyro = np.asarray(gyro_dps)
        if gyro.shape != acc.shape or not np.isfinite(gyro).all():
            raise ValueError("gyro samples do not match accelerator window")
        out["gyro_ac_rms_dps"] = rms(gyro - gyro.mean(axis=0)).tolist()
    flags = []

    def spectrum(x):
        return (abs(np.fft.rfft(x * np.hanning(len(x))[:, None], axis=0)) ** 2).sum(
            axis=1
        )

    # Search the useful accelerometer passband, independent of carrier or duty.
    power = spectrum(ac)
    f = np.fft.rfftfreq(n, 1 / fs)
    peaks = [int(p) for p in find_peaks(power)[0] if 5 <= f[p] <= min(400, fs / 2)]
    if not peaks or max(power[p] for p in peaks) <= 1e-12:
        return dict(out, quality_flags=["no_spectral_peak"])
    peaks.sort(key=lambda i: power[i], reverse=True)
    p = peaks[0]
    out["dominant_hz"] = float(f[p])
    # Strong subharmonics make the fundamental ambiguous; retain observed peaks.
    if any(
        power[i] > 0.08 * power[p]
        and any(abs(f[p] - k * f[i]) <= 2 * fs / n for k in (2, 3, 4))
        for i in peaks[1:]
    ):
        flags.append("fundamental_ambiguous")
    if 0 < p < len(power) - 1:
        l, c, r = np.log(np.maximum(power[p - 1 : p + 2], 1e-24))
        offset = (
            np.clip(0.5 * (l - r) / (l - 2 * c + r), -0.5, 0.5) if l - 2 * c + r else 0
        )
    else:
        offset = 0
    freq = (p + float(offset)) * fs / n
    band = (f >= 5) & (f <= min(400, fs / 2))
    share = float(power[max(0, p - 2) : p + 3].sum() / power[band].sum())
    halves = [spectrum(block) for block in np.array_split(ac, 2)]
    half_freq = []
    for block, pw in zip(np.array_split(ac, 2), halves):
        hf = np.fft.rfftfreq(len(block), 1 / fs)
        mask = (hf >= 5) & (hf <= min(400, fs / 2))
        half_freq.append(float(hf[mask][np.argmax(pw[mask])]))
    if abs(half_freq[0] - half_freq[1]) > max(4 * fs / n, 0.04 * freq) or share < 0.20:
        flags.append("unstable_or_broad_peak")
    if flags and n % 2 == 0:
        out["harmonic_pair_base_hz"] = harmonic_pair_base(halves, hf, freq)
    out.update(
        peak_hz=freq,
        peak_power_fraction=share,
        half_window_peak_hz=half_freq,
        spectral_peaks_hz=[
            float(f[i]) for i in peaks[:6] if power[i] > 0.01 * power[p]
        ],
        harmonics=[
            {
                "order": k,
                "hz": float(f[i]),
                "relative_power": float(power[i] / power[p]),
            }
            for k in range(2, 6)
            for i in peaks
            if abs(f[i] - k * freq) < 2 * fs / n and power[i] > 0.01 * power[p]
        ],
    )
    if not calibration:
        return dict(out, quality_flags=flags + ["axes_unverified"])
    signs = np.asarray(calibration["axis_signs"])
    theta, alpha = np.radians([calibration["theta_deg"], calibration["floor_deg"]])
    if (
        signs.shape != (3,)
        or not np.all(np.isin(signs, [-1, 1]))
        or np.prod(signs) != 1
        or not np.isfinite([theta, alpha]).all()
        or abs(alpha) >= np.pi / 2
    ):
        raise ValueError("invalid signed axes or floor calibration")
    x, y, z = (ac * signs).T
    forward = x * np.cos(theta - alpha) - y * np.sin(theta - alpha)
    normal = x * np.sin(theta - alpha) + y * np.cos(theta - alpha)
    motion = np.array([forward, normal]).T
    t = 2 * np.pi * freq * np.arange(n) / fs
    # Fit both channels to the same sinusoid; amplitude is peak, phase N minus F.
    coeff = np.linalg.lstsq(
        np.column_stack([np.cos(t), np.sin(t), np.ones(n)]), motion, rcond=None
    )[0][:2]
    phasors = coeff[0] - 1j * coeff[1]
    amp = abs(phasors)
    u, s, _ = np.linalg.svd(coeff.T)
    det = np.linalg.det(coeff.T)
    directed = bool(s[0] > 1e-10 and s[1] / s[0] > 0.02)
    out.update(
        forward_rms_g=float(rms(forward)),
        normal_rms_g=float(rms(normal)),
        out_rms_g=float(rms(z)),
        forward_abs_peak_g=float(abs(forward).max()),
        normal_min_g=float(normal.min()),
        normal_max_g=float(normal.max()),
        gamma=float(max(0, -normal.min()) / np.cos(alpha)),
        forward_peak_g=float(amp[0]),
        normal_peak_g=float(amp[1]),
        forward_displacement_um=float(amp[0] * G * 1e6 / (2 * np.pi * freq) ** 2),
        normal_displacement_um=float(amp[1] * G * 1e6 / (2 * np.pi * freq) ** 2),
        phase_normal_minus_forward_deg=float(
            np.angle(phasors[1] * phasors[0].conjugate(), deg=True)
        )
        if min(amp) > 1e-8
        else None,
        ellipse_axis_deg=float(np.degrees(np.arctan2(u[1, 0], u[0, 0])) % 180),
        ellipse_ratio=float(s[1] / s[0]) if s[0] else None,
        ellipse_coeff=coeff.tolist(),
        handedness=("CCW" if det > 0 else "CW") if directed else "indeterminate",
        quality_flags=flags,
    )
    return out
