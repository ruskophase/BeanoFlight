# Browser commissioning desktop

Run PinkPlane and Camera Tuner on the Jetson without a physical display. The
Raspberry Pi displays the existing tools in Firefox; capture, measurements and
files stay on the Jetson. This is an on-demand maintenance session, not a
replacement for the production machine service.

## Operator use

Start on the Jetson:

```bash
systemctl --user start beano-commissioning.target
```

On the Raspberry Pi, open:

<http://127.0.0.1:8097/vnc.html?autoconnect=true&resize=off&quality=9&compression=2&reconnect=true&reconnect_delay=2000>

The Pi's application menu also has **Beano commissioning**, which opens this URL
in Firefox. This shortcut opens the viewer; the Jetson service must already be
running. After a Jetson reboot, start the target with the command above.

The address is local to the Pi. A dedicated authenticated SSH connection to the
Jetson carries the display and input. Both the VNC server and browser gateway
listen on loopback only; no desktop port is exposed on the LAN. VNC's local
endpoint has no additional password because access between machines is through
SSH. Do not change these services to listen on public or LAN interfaces.

Choose **PinkPlane — Simulator**, **PinkPlane — Live cameras**, or **Camera Tuner**
in the launcher. Close the current application's window before opening another.
The virtual screen is **1920×1080**. Press **F11** in Firefox on the Pi to use its
full 1080p display; press F11 again to return to the browser controls. The link
disables noVNC scaling, so the desktop is displayed at 1:1 size with browser zoom
at 100% (Ctrl+0). In a smaller browser window, scroll to see the whole desktop,
or select **Local Scaling** in noVNC's settings to fit it. Display scaling never
changes the pixels used for camera measurements. PinkPlane's own two preview
panels remain smaller than each camera's full 1456×1088 capture.
The commissioning browser serves a private runtime copy of the packaged noVNC
assets. Ubuntu 22.04's old client fixes JPEG quality at 6 and ignores a quality
URL option; this copy requests quality 9 for clearer focus inspection. The
distribution files are unchanged. This is still a display preview, not a colour
measurement source; PinkPlane computes its measurements from local camera frames.

Live PinkPlane launches with the editable CamL/CamR profiles in
`beano_dataset_tools/imx296_calibration/calibration_profiles/`. It does not edit
an immutable Camera Tuner final product. Its default working directory is
`pinkplane-align`, so detector settings, homographies and nozzle maps retain
their usual locations. Camera Tuner uses its normal project directory.

Camera tools take the shared station's exclusive camera reservation for their
entire lifetime. Active sorting jobs or BeanoScope Live sessions prevent a tool
from opening. The wrapper also checks for already-open video devices. The
simulator does not reserve or open cameras. Always use these launch buttons for
live camera work: a manually launched desktop application does not acquire this
wrapper's reservation.

PinkPlane still needs externally supplied triggers and illumination. The launcher
sets its camera adapter to **60 Hz**, matching new Camera Tuner sessions. Set the
separate Waveform Controller to **60 Hz** for PinkPlane as well;
launching or closing this desktop never starts or stops motor, valve or optical
outputs. Camera Tuner retains its existing explicit acquisition controls.

The current editable CamL/CamR profiles use **60 Hz**, **50 µs trigger LOW** and
**20 µs illumination lead / 16 µs GUI lag**. The latter corresponds to about
1.74 µs beyond the IMX296's modelled 64.26 µs integration interval. Fresh Camera
Tuner sessions default to 60 Hz; previously saved sessions keep their recorded
rate. This configuration prepares a new calibration, and does not turn an old
calibration product into a newly validated 60 Hz product.

Closing the browser disconnects the viewer but leaves the application and its
camera reservation running, so work survives a browser or LAN interruption.
Close the tool before returning to sorting. To stop the entire desktop:

```bash
systemctl --user stop beano-commissioning.target
```

The launcher's close button also offers to stop the desktop. Save calibration
work before stopping it. These units are intentionally not enabled at boot.

## Installation on this station

```bash
sudo apt-get install --no-install-recommends \
  tigervnc-standalone-server tigervnc-common novnc websockify openbox
mkdir -p ~/.config/systemd/user
cp deploy/jetson/beano-commissioning*.service \
   deploy/jetson/beano-commissioning.target ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user start beano-commissioning.target
```

The user units assume the checkout lives at `~/Beano/BeanoFlight`. The Pi tunnel
uses `~/.ssh/beano_commissioning_pi_ed25519` and the existing pinned Pi host key.
Its separate authorized-key entry on the Pi permits only this Jetson address,
loopback port 8097 forwarding, and no shell, PTY, agent or X11 forwarding. The
existing restricted diagnostics identity is unchanged. Provision this dedicated
identity before starting the tunnel on a new station. Adapt the Pi address,
account and identity in the tunnel unit when moving stations.
No private keys or X authentication cookies belong in the repository.

The virtual display runs separately from GDM and does not depend on a working
DisplayPort connection or `graphical.target`. It sends at most ten screen
updates per second; this does not change camera acquisition settings. There is
no need to change boot settings to try it. Stop the commissioning desktop during
production to release its CPU and memory.

Diagnostics:

```bash
systemctl --user status 'beano-commissioning*'
sudo journalctl _SYSTEMD_USER_UNIT=beano-commissioning-desktop.service -n 80
```

Per-tool logs are private files in `~/.local/state/beano-commissioning/`.

## Station validation — 26 December 2026

- Opened the simulator by clicking its launcher through Firefox on the Pi;
  both animated previews, overlays and graphs rendered.
- Opened both real cameras for an eight-second 45 Hz trigger/illumination check.
  PinkPlane showed approximately 45 frames/s and 63 detected holes per camera.
  This used the existing exposure/illumination timings, not a new calibration.
- Confirmed job admission was blocked for the live tool's lifetime and became
  available after its window closed. Camera Tuner also opened successfully.
- Restarted the SSH connection and confirmed that the virtual desktop PID and
  application survived, then checked the browser endpoint from the Pi again.
- Stopped and restarted the complete desktop; verified the browser's quality-9
  asset, unchanged packaged files, free camera devices and released reservation.
- Confirmed the controller lease was released, all outputs were off and the
  original 60 Hz trigger setting was restored after the bounded check. The
  release HTTP call exceeded the diagnostic's two-second response timeout;
  subsequent state checks confirmed release and stopped outputs. Calibration
  profiles, nozzle maps and final products were not modified.
- Changed the initial 1920×1200 desktop to 1920×1080 and disabled browser
  downscaling for the Pi's 1080p monitor. Applied the resolution change live,
  without restarting the user's open PinkPlane session.
- Subsequently changed the calibration workflow to the user's requested 60 Hz
  and illumination 20/16 µs. The updated PinkPlane suite passed 91 tests and
  Camera Tuner passed 58 tests, including preservation of legacy session rates.
  A bounded 20-second live check showed 63 holes in each camera. Displayed
  capture rates varied around 56–60 fps, so this check establishes live alignment
  operation, not loss-free sustained production capture. Control was released
  and all outputs confirmed off afterwards. The before/after working profiles,
  screenshots and check result are under
  `var/diagnostics/calibration-60hz-20261226T133408Z/` in this checkout.
