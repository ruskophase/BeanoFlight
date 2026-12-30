# External recording storage

The Jetson uses the Lexar SSD, UUID `56EA-B831`, mounted at
`/mnt/beano-recordings` by its existing `/etc/fstab` entry. The filesystem
remains exFAT; existing files were retained. New machine-job artifacts are in
`/mnt/beano-recordings/Beano/machine-jobs/<job UUID>/`.

The active machine-job configuration adds:

```json
{
  "artifact_root": "/mnt/beano-recordings/Beano/machine-jobs",
  "artifact_mount": "/mnt/beano-recordings",
  "artifact_device_uuid": "56EA-B831"
}
```

`data_root` remains on the internal drive. It contains the numerical journal,
admission locks and any valve audit databases. The external directory contains
the request, calibration/map snapshots, result, stereo crops and RAW recording
when that image mode is selected. Image modes retain their existing meaning:
`stereo` saves crops only; `raw` saves full RAW frames; `none` discards image data
after measurement.

The service rejects new jobs if the required disk is unmounted, read-only or
has the wrong UUID. It checks storage availability and free-space reserves
during a run as well. A missing disk never silently redirects recordings to
the internal mountpoint directory. Job status pins the artifact directory;
crop delivery accepts only configured locations and committed image records.
Historical crops on the internal drive remain readable.

On 2026-12-28 the USB connection negotiated 10 Gbit/s. A 256 MiB write, flush
and read check passed at approximately 333 MiB/s, with 946 GiB free. This was
a short functional check, not qualification for sustained dual-camera RAW
capture at 60 Hz. The initial optical validation uses stereo crops.

Run tests with the project's test environment:

```sh
python -m pytest -q tests/test_machine_storage.py tests/test_machine_crops.py tests/test_machine_jobs.py tests/test_machine_cutoff.py
```
