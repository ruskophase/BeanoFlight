# Jetson boot profiles

For operating PinkPlane and Camera Tuner from the Raspberry Pi without a physical
Jetson monitor, see [Browser commissioning desktop](commissioning-desktop.md).

`install_boot_profiles.py` derives six Beano entries from the active dual-IMX296
extlinux entry and retains every unrelated entry, including the original kernel
fallback. It makes a timestamped backup before an atomic replacement.

Install and enable the conditional clock-locking service:

```bash
sudo install -m 0644 deploy/jetson/beano-performance-clocks.service \
  /etc/systemd/system/beano-performance-clocks.service
sudo systemctl daemon-reload
sudo systemctl enable beano-performance-clocks.service
```

Preview, then install the boot menu:

```bash
python3 deploy/jetson/install_boot_profiles.py
sudo python3 deploy/jetson/install_boot_profiles.py --apply
```

Headless entries add `systemd.unit=multi-user.target` for that boot only.
Performance entries add `beanoflight.performance=1`, which activates the
conditional service and runs `jetson_clocks`. The selected `nvpmodel` power mode
remains independently persistent; this Jetson should remain in `MAXN_SUPER`.

The default is **Beano Headless Performance**, selected after **10 seconds**
without a menu selection (`TIMEOUT 100`, in tenths of a second). Desktop and
safe-driver entries remain available for an explicit selection. Installing this
configuration changes the next boot; it does not alter the current session.
The performance service does nothing on normal, headless-only, or safe-driver boots.
All headless profiles start the normal multi-user target, so the existing SSH
service remains available without starting the graphical desktop.

On an unattended station, enable user lingering so already-enabled Beano user
services start without an interactive login:

```bash
sudo loginctl enable-linger doceave
```

This was applied on 29 December 2026. It does not enable disabled user services;
the commissioning valve service remains an explicitly started service. The
browser commissioning desktop is also started on demand. Stop its target after
calibration when measuring sorting performance:

```bash
systemctl --user stop beano-commissioning.target
```

On the development Jetson, the UEFI selector numbers these entries from zero:

```text
0  primary kernel
1  Beano Desktop
2  Beano Desktop Performance
3  Beano Headless
4  Beano Headless Performance
5  Beano Safe Driver Desktop
6  Beano Safe Driver Headless
```

Use the entry label rather than relying on the number if another boot entry is
later inserted. After boot, verify the selected profile with `/proc/cmdline`.
Headless Performance must contain both `systemd.unit=multi-user.target` and
`beanoflight.performance=1`.

The measured effect of clock locking is recorded in
[`docs/benchmarks/2026-08-20-jetson-clocks.md`](../../docs/benchmarks/2026-08-20-jetson-clocks.md).
