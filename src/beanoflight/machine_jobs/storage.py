"""Keep numerical journals local while recording artifacts use a mounted disk."""
import os
from pathlib import Path


def artifact_root(config):
    root = Path(config.get('artifact_root', config['data_root'])).expanduser().resolve()
    if not config.get('artifact_root'):
        return root
    if not config.get('artifact_mount'):
        raise ValueError('Recording storage requires an artifact_mount')
    mount = Path(config['artifact_mount']).expanduser().resolve()
    if not root.is_relative_to(mount):
        raise ValueError('Recording directory must be inside its configured mount')
    if not mount.is_mount():
        raise ValueError(f'Recording SSD is not mounted: {mount}')
    expected = config.get('artifact_device_uuid')
    if expected:
        if Path(expected).name != expected:
            raise ValueError('Invalid recording device UUID')
        device = Path('/dev/disk/by-uuid') / expected
        if not device.exists() or device.stat().st_rdev != mount.stat().st_dev:
            raise ValueError('The mounted recording disk has a different device UUID')
    if os.statvfs(mount).f_flag & os.ST_RDONLY:
        raise ValueError('Recording SSD is read-only')
    return root
