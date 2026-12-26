# Private browser file storage on macOS

The provider leases a fresh 64 MiB HFS+ volume for one browser file check. The controller supplies an existing absolute mode-0700 directory owned by its unprivileged user. The lease yields a new mode-0700 directory on the mounted volume. The backing image and controller receipts sit on the host filesystem. A separate image per lease gives each concurrent check its own capacity.

| Physical probe | Volume bytes | Ordinary data at `ENOSPC` | Empty files at `ENOSPC` | Cleanup |
| --- | ---: | ---: | ---: | --- |
| [16 MiB exploratory image](storage-16m-proof.json) | 16,777,216 | 16,318,464 | 39,731 | Verified |
| [64 MiB candidate provider](storage-64m-proof.json) | 67,108,864 | 65,470,464 | 160,256 | Verified |

Each probe starts with a fresh unprivileged scratch directory. The data run writes 64 KiB blocks until `ENOSPC`. After unlinking that filler, the metadata run creates ordinary empty files until `ENOSPC`. Backing allocation equals the declared volume size before and after both runs. The file counts are observations, since available data and catalog space vary with the operation mix.

## Mount and teardown

The checked paths below come from the lease's new directory. The provider runs these operations without prompting for credentials or opening Finder.

```sh
/usr/bin/hdiutil create -size 64m -type UDIF -fs HFS+ -layout NONE \
  -volname 'Private Hermes Browser Storage' -nospotlight "$image"
/usr/bin/hdiutil attach "$image" -mount required -mountpoint "$mountpoint" \
  -nobrowse -noautoopen -plist
/usr/bin/hdiutil info -plist
/sbin/mount
/usr/bin/hdiutil detach "$device"
/usr/bin/hdiutil info -plist
```

The lease verifies owner, permissions, file type, link count, logical size and allocated size of the new image. The attach receipt and inventory must agree on the canonical backing path, one whole block device and the requested mountpoint. The volume must be HFS+, marked `nobrowse`, and report exactly 67,108,864 bytes on a distinct device. Following ordinary detach, the provider confirms that inventory no longer lists the image and that any remaining mountpoint is on the host device before removing its own empty paths and image. Ambiguous ownership or a failed detach stops cleanup and retains the scratch path for inspection.

```sh
python docs/research/kernel-slice-validation/project-evidence/browser-file-capability/storage_volume_probe.py
scripts/run_tests.sh --file-retries 0 -j 1 \
  docs/research/kernel-slice-validation/integration/test_private_browser_file_storage.py
```

## Browser integration

The caller must place the browser download directory, profile, home, temporary directories and caches beneath the yielded root and close that browser before the lease ends. Failed setup or teardown is a held check. Cold review uses the receipt and archives outside the lease. The two storage probes establish the aggregate filesystem bound using ordinary files. Chrome viability, controller wiring and a live E2 delivery each require their own evidence.
