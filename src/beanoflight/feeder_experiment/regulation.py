"""Window validation and bounded duty corrections shared by trials and live feeding."""

import math

DEFAULT_TARGET_G = 2.8
STOP_RMS_G = 4.0
MIN_MECHANICAL_HZ, MAX_MECHANICAL_HZ = 50, 150
BAND_G = 0.05
MIN_PWM, MAX_PWM = 27.0, 35.0
INITIAL_PWM, CARRIER_HZ = 30.0, 2000
# Full, checksummed FIFO data took 2.17–2.52 s to reach the host in commissioning.
MAX_SAMPLE_AGE_S = 3.5


def next_duty(
    duty, raw, previous_filtered, target_g=DEFAULT_TARGET_G, bounds=(MIN_PWM, MAX_PWM)
):
    lower, upper = bounds
    if not lower <= duty <= upper or not math.isfinite(raw) or raw <= 0:
        raise ValueError("invalid duty or accelerometer RMS")
    filtered = raw if previous_filtered is None else 0.6 * raw + 0.4 * previous_filtered
    error = target_g - filtered
    # Do not keep integrating if the newest sample has already crossed the target.
    if (
        abs(error) <= BAND_G
        or abs(target_g - raw) <= BAND_G
        or error * (target_g - raw) <= 0
    ):
        return duty, filtered
    correction = max(-0.4, min(0.4, 2.0 * error))
    return round(max(lower, min(upper, duty + correction)), 1), filtered


def fresh_window(w, issued_ns, now, *, require_conveyor=True):
    spectral_flags = {"unstable_or_broad_peak", "fundamental_ambiguous"}
    flags = set(w["quality_flags"])
    if flags - {"axes_unverified"} - spectral_flags:
        raise RuntimeError(f"unusable accelerometer evidence: {w['quality_flags']}")
    if not (
        issued_ns < w["start_ns"] < w["end_ns"] <= now
        and now - w["end_ns"] < MAX_SAMPLE_AGE_S * 1e9
    ):
        raise RuntimeError("stale or unaligned accelerometer window")
    if not 0 < w["vector_ac_rms_g"] < STOP_RMS_G:
        raise RuntimeError("RMS outside the trial's operating guard")
    if require_conveyor and (w["enable_high_reads"] or not w["step_rising_edges"]):
        raise RuntimeError("missing conveyor drive evidence")
    frequency = w.get("peak_hz", 0)
    if flags & spectral_flags:
        frequency = w.get("harmonic_pair_base_hz")
        if frequency is None:
            return False
    if not MIN_MECHANICAL_HZ <= frequency <= MAX_MECHANICAL_HZ:
        raise RuntimeError(
            f"Tray vibration measured {frequency:.1f} Hz, outside the "
            f"{MIN_MECHANICAL_HZ}–{MAX_MECHANICAL_HZ} Hz operating range "
            f"({w['vector_ac_rms_g']:.2f} g RMS)"
        )
    return True
