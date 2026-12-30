# Beano ESP32-S2 actuator firmware

This ESP-IDF application turns a LOLIN/WEMOS ESP32-S2 Mini into a hardware-timed
seven-channel scheduler for the populated SX11 valve-driver breakout. The Jetson
sends future absolute schedules over native USB CDC. A 1 MHz GPTimer interrupt
checks the fixed schedule table every 100 us and
changes GPIO outputs with per-gate reference counts, so overlapping bean plans
cannot close a shared gate prematurely.

Safety behaviour:

- CRC32 protects every newline-delimited command and event.
- Schedules less than 200 us ahead, longer than 100 ms, malformed, or outside
  the seven-bit channel mask are rejected. The 200 us admission floor spans two
  100 us scheduler scans; mechanical valve lead time remains a separate,
  longer host policy.
- BeanoActuator applies a 300 us host-admission floor before the board's
  200 us firmware floor, leaving approximately one scheduler scan for native
  USB transfer and table insertion.
- A 500 ms communication watchdog cancels pending work and forces every output
  low. The bounded boot test is exempt so it can finish without a USB host;
  manual tests retain the watchdog.
- ALL_OFF, CANCEL, duplicate plan acknowledgements, a bounded 64-plan table,
  and a fixed valve-channel test are supported.
- Wi-Fi, Bluetooth and radio PHY components are excluded by a minimal build
  with explicit dependencies; CMake rejects any build that adds them back.
  No radio is initialized. The ESP32-S2 has no Bluetooth radio hardware.
  Power management is unused; the CPU runs at 240 MHz.

The GPIO mapping is shared with beanoflight.esp32_actuator.GATE_GPIO_MAP.
GPIO19/GPIO20 remain reserved for native USB, and GPIO15 remains the board's
built-in status LED.

## Populated breakout channels

Left and right are defined **as viewed by CamL**. Each populated channel has an
LED indicator and a FET valve switch. The driver now has seven populated valves.
Outputs retain active-high switching (HIGH on, LOW off); the breakout's actual
FETs drive the switched coil returns.

| CamL position | Logical gate | Valve label | Physical driver | Terminal | GPIO | USB mask bit |
| --- | ---: | --- | --- | --- | ---: | ---: |
| Left-most | -3 | -V3 | V7 | J8 | 7 | 6 |
| Left | -2 | -V2 | V6 | J7 | 6 | 5 |
| Left of centre | -1 | -V1 | V5 | J6 | 5 | 4 |
| Centre | 0 | V0 | V4 | J5 | 4 | 3 |
| Right of centre | +1 | +V1 | V3 | J4 | 3 | 2 |
| Right | +2 | +V2 | V2 | J3 | 2 | 1 |
| Right-most | +3 | +V3 | V1 | J2 | 1 | 0 |

The operator confirmed this wiring on 26 December 2026. Physical driver labels
increase **right to left** as viewed by CamL. Firmware mask bits follow the
physical drivers; the host translates signed logical positions to these bits.
Do not obtain the bit number by enumerating the logical gates left to right.
The waveform/illumination/speaker controller is the separate ESP32-S3; this
valve application continues to target ESP32-S2.

Physical valve outputs V1–V7 occupy terminals J2–J8 on GPIO1–7. GPIO15 remains
the status LED. All seven outputs are initialized LOW, then the following
sequence runs once on **every boot/reset**, even with no USB host connected.
Each pulse switches the indicator and the corresponding valve FET.

| Channel | On from sequence start | Off |
| --- | ---: | ---: |
| Physical V1 / GPIO1 | 0 ms | 50 ms |
| Physical V2 / GPIO2 | 500 ms | 550 ms |
| Physical V3 / GPIO3 | 1,000 ms | 1,050 ms |
| Physical V4 / GPIO4 | 1,500 ms | 1,550 ms |
| Physical V5 / GPIO5 | 2,000 ms | 2,050 ms |
| Physical V6 / GPIO6 | 2,500 ms | 2,550 ms |
| Physical V7 / GPIO7 | 3,000 ms | 3,050 ms |

Pulse starts are 500 ms apart, leaving 450 ms off between pulses. The existing
100 us hardware-timer scan controls the edges. All outputs remain LOW after
completion. `ALL_OFF` cancels the sequence immediately, including its remaining
pulses; it never resumes without a new test command or board reset.

The operator confirmed on 26 December 2026 that the inherited **50 ms** test
pulses are suitable for the installed valves and driver. That confirmation
supersedes the earlier generic PCB guide's 20 ms test envelope for this
installation; it does not establish other pulse widths or sustained duty limits.

The CRC-protected `TEST,<request>` command runs the same seven-channel sequence
as boot: **V1 → V2 → V3 → V4 → V5 → V6 → V7**, or
**+V3 → +V2 → +V1 → V0 → -V1 → -V2 → -V3** in CamL coordinates.
There are no timing arguments. It replies with `ACK` when started or `ERR BUSY`
if a test or sorting plan already occupies the board. Sorting schedules are
also rejected during the test. `PING` replies include the current output mask
and test-active flag. USB console writes are not used to advance the sequence.

The WebGUI's **Valve channel test** panel uses BeanoActuator's local control
endpoint (`tcp://127.0.0.1:5592`). BeanoActuator remains the only process opening
this USB device. The WebGUI reports a successful start only after the firmware
ACK; failed or timed-out start requests are never automatically retried.

The USB identity is `beano-actuator-v4-7valve`: update host and firmware together.
The old `beano-actuator-v3-3valve` mapping is incompatible and cannot synchronize
with the new host. Mask 1 is the right-most valve, mask 8 is the central valve,
and mask 64 is the left-most valve. All seven bits form mask 127.

Pinkplane retains its historical centred logical numbering: `valve_channel`
7 through 13 represent logical -3 through +3, ordered left to right. These fields
are **not** GPIO numbers, physical driver labels or USB mask bits. The new live
sorting path requires all seven mapped nozzles. Do not relabel the old three-nozzle
calibration to make it pass: acquire a new geometric alignment.

Start the actuator with `--commissioning` while that alignment is pending.
Manual channel tests and STOP remain available, but every automatic sorting
plan is rejected. The WebGUI displays this state and reads the wiring and test
order from the actuator. Remove that flag only after the new seven-nozzle map
has been verified. Electrical wiring is recorded separately in
[`valve-wiring-2026-12-26.json`](../../docs/deployment/valve-wiring-2026-12-26.json).

## Build and flash

Use ESP-IDF 6.0.2 or a compatible release:

```bash
source /path/to/esp-idf/export.sh
cd firmware/esp32_s2_actuator
idf.py set-target esp32s2
idf.py build
idf.py -p /dev/serial/by-id/usb-Espressif_ESP32-S2_84:f7:03:f2:9c:de-if00 flash
```

The path above is the stable path of the development board used for this build;
confirm it with `ls -l /dev/serial/by-id` before flashing another machine.
Native USB uses GPIO19/GPIO20 and exposes the firmware console as a CDC device.
On this board, flashing can temporarily change the USB serial descriptor to `0`.
The 2026-12-26 deployment used one continuous esptool session for the full 4 MB
backup, application-only write and exact readback. A watchdog reset restored
the MAC-based USB identity after the ordinary RTS reset retained descriptor `0`.
Always identify the S2 by its chip MAC before writing; the S3 is a separate device.
After flashing, start `beano-actuator` or use the launcher's **Start all**. Wait
until BeanoActuator reports `ESP32 synchronized`, then use
**Test outputs (50 ms, 500 ms apart)** to chase all seven populated channels, right to left.

For WebGUI-only operation, run `beano-actuator --headless --commissioning --serial <valve-board-port>`
in place of the normal BeanoActuator window. Do not run both instances together.
The WebGUI still connects separately to the motor/illumination controller.
`BEANO_VALVE_CONTROL_ENDPOINT` can override the local bridge endpoint in both
processes; keep it on loopback. The API provides status, fixed test and stop only.
