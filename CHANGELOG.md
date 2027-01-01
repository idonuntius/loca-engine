# Changelog

All notable changes to the Loca Location Engine (`loca-engine`).

## 0.1.4 — 2027-01-01

- **Fixed: teleport failed on iOS 27** with `could not open location simulation channel:
  [Errno 61] Connection refused`, while Connection Doctor still reported 6/6. The engine now
  opens Apple's native device tunnel in-process and uses its RSD connection directly, instead of
  reconnecting to the port printed by a `start-tunnel` child process (on iOS 27 that port is
  already closed by the time we connect). Verified on an iPhone with iOS 27.3; iOS 26 and earlier
  are expected to keep working but have not been re-verified.
- **Connection Doctor now actually opens the Location Simulation channel** (without sending a
  location) and reports it as failed if it cannot, instead of showing it green once the tunnel
  is up.
- **Fixed: Connection Doctor could hang ("device not responding") while a location was being
  simulated.** The Developer Disk Image check leaked a service connection; it is now closed.

## 0.1.3 — 2026-10-11

- **The engine reports its version.** `GET /health` now returns `{"status": "ok", "version": …}`
  and `loca-engine --version` prints it. Loca.app uses this to offer an in-app update when a
  newer engine is published in the Homebrew tap.

## 0.1.2 — 2026-10-10

- **Held locations are re-sent every second.** While no new location is being sent, the engine
  re-sends the current coordinate once per second, like a real GPS emitting a fresh fix. Apps
  that ignore stale fixes (e.g. Flutter's `location` plugin drops fixes older than 15 s) now
  keep receiving the simulated location after a teleport instead of showing no location.
- **Much faster startup of the Homebrew binary.** The standalone engine is now a PyInstaller
  onedir bundle instead of a single self-extracting file, so it starts in well under a second
  (was 5–10 s per launch, paid again for every RSD tunnel), and stopping it no longer risks
  leaving an orphaned tunnel process behind.

## 0.1.1 — 2026-10-05

- Fix: the standalone engine binary can now open the RSD tunnel (frozen builds re-invoke a
  bundled pymobiledevice3 CLI instead of shelling out to a nonexistent
  `python -m pymobiledevice3`). Location simulation works in the Homebrew-distributed engine.

## 0.1.0 — 2026-10-05

- First public release of the Loca Location Engine (GPL-3.0-or-later).
