"""Installed seven-valve electrical mapping, confirmed by the operator 2026-12-26.

Logical gates increase from left to right as viewed by CamL. Physical driver
labels V1 through V7 increase in the opposite direction. Firmware mask bits
always address physical outputs: bit zero is V1 / GPIO1.
"""

FIRMWARE_PROTOCOL = "beano-actuator-v4-7valve"
WIRING_ID = "caml-right-to-left-v1-v7-20261226"
GATE_INDICES = tuple(range(-3, 4))
GATE_GPIOS = tuple(4 - gate for gate in GATE_INDICES)
GATE_GPIO_MAP = dict(zip(GATE_INDICES, GATE_GPIOS))
GATE_MASK_MAP = {gate: 1 << (gpio - 1) for gate, gpio in GATE_GPIO_MAP.items()}
GATE_LABELS = {gate: "V0" if gate == 0 else f"{'+' if gate > 0 else '-'}V{abs(gate)}"
               for gate in GATE_INDICES}
# Pinkplane's historical logical channel numbering has its centre at 10.
# These IDs are neither GPIOs nor physical mask bits.
NOZZLE_MAP_CHANNELS = tuple(gate + 10 for gate in GATE_INDICES)
TEST_GATE_ORDER = tuple(reversed(GATE_INDICES))
TEST_PULSE_MS = 50
TEST_SPACING_MS = 500


def channel_mapping():
    """Return the operator-facing map in CamL left-to-right order."""
    return [dict(gate=gate, label=GATE_LABELS[gate], physical_valve=f"V{gpio}",
                 terminal=f"J{gpio + 1}", gpio=gpio, mask_bit=gpio - 1,
                 nozzle_map_channel=gate + 10)
            for gate, gpio in GATE_GPIO_MAP.items()]


def test_sequence():
    return [f"V{GATE_GPIO_MAP[gate]} ({GATE_LABELS[gate]})" for gate in TEST_GATE_ORDER]


def validate_wired_layout(layout):
    if tuple(gate.valve_channel for gate in layout.gates) != NOZZLE_MAP_CHANNELS:
        raise ValueError('Live sorting requires a new seven-nozzle map in CamL left-to-right order; the old three-valve alignment is not valid')
