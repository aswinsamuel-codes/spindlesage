# RFC 0001: Clip-on vibration sensor

| | |
|---|---|
| Status | **Proposed. Nothing is built.** No hardware, firmware, endpoint or table exists |
| Created | 2026-12-22 |
| Builds on | Machine-bound ingest keys (0.2.0) |

## Summary

A small, battery- or USB-powered device that clips onto a machine, measures vibration, and sends a short summary of features to SpindleSage every few seconds. It **only reads**. It has no actuator, no output to the machine, and no remote command channel.

The aim is trending: noticing that a machine vibrates differently from its own normal. It is not a safety device and not a replacement for a professional condition-monitoring system.

## Figures and sources

Figures marked **unverified** were seen only in search summaries or snippets during planning, not in a datasheet or standard. Confirm every one before buying parts or relying on it.

## Hardware

### Sensor

| Option | Key figures | Status |
|---|---|---|
| **ST IIS3DWB** (preferred) | 3-axis digital accelerometer; up to ±16 g; output data rate about 26.7 kHz; flat bandwidth about 6.3 kHz (typical); about 1.1 mA | From ST's product summary; **confirm in the datasheet** |
| Analog Devices ADXL1002 (alternative) | Single-axis, wider bandwidth, analogue output | **Unverified**: seen only in a search summary |
| A reference IEPE accelerometer and data acquisition | Calibrated | For bench checks only, not in the device |

### Controller and radio

1. **First:** ESP32-S3 over Wi-Fi, powered by USB. Simple to develop, no battery questions.
2. **Alternative:** nRF5340 (Bluetooth Low Energy) with a small gateway that forwards to the API. For places without Wi-Fi or power.

### Mounting

| Method | Good for |
|---|---|
| Magnet | Trending over weeks. Easy to move. Its own resonance limits high frequencies |
| Adhesive pad or threaded stud | Bearing work, where higher frequencies matter |

Never mount it:

- on moving parts, guards, doors, interlocks or emergency stops;
- inside electrical cabinets;
- on hot surfaces;
- in explosive atmospheres (no ATEX/IECEx rating is planned).

Do not drill or tap a machine without the machine maker's agreement.

## Feature message

The device computes features on board and sends JSON. Raw waveforms are not sent.

```json
{
  "schema": "spindlesage.vibration",
  "schema_version": 1,
  "device_id": "vib-0001",
  "machine_id": "cnc-sim-01",
  "boot_id": "6f1c2a90",
  "seq": 1842,
  "timestamp": "2026-12-22T10:15:30.000Z",
  "clock_synced": true,
  "data_nature": "unverified",
  "experimental": true,
  "mount": "magnet",
  "location": "spindle housing, top",
  "sample_rate_hz": 26667,
  "window_s": 1.0,
  "valid_band_hz": [10, 1000],
  "axes": {
    "x": {"velocity_rms_mm_s": 1.8, "accel_rms_g": 0.21, "accel_peak_g": 0.95,
          "crest_factor": 4.5, "kurtosis": 3.2,
          "envelope_peaks_hz": [118.0, 236.0]},
    "y": {"velocity_rms_mm_s": 1.5, "accel_rms_g": 0.18, "accel_peak_g": 0.80,
          "crest_factor": 4.4, "kurtosis": 3.1,
          "envelope_peaks_hz": [118.0]},
    "z": {"velocity_rms_mm_s": 0.9, "accel_rms_g": 0.11, "accel_peak_g": 0.41,
          "crest_factor": 3.7, "kurtosis": 3.0,
          "envelope_peaks_hz": []}
  },
  "temperature_c": 41.5,
  "clipped": false,
  "firmware": "0.1.0+abc1234"
}
```

All values are examples. `valid_band_hz` states the band the mount and sensor can honestly cover; `clipped` is true when any sample hit the sensor's limit in that window.

## Proposed API (not built)

- `POST /vibration`: accepts one feature message. Validated like telemetry (no `NaN` or infinity, physical limits, size limit).
- A new, **additive** SQLite table for vibration features. No change to existing tables.
- A new `sensor` role, bound to **one device and one machine**, building on 0.2's bound ingest keys. A sensor key can send vibration messages for its machine and nothing else.
- De-duplication by `device_id`, `boot_id` and `seq`, so retries do not double-count.
- Not audited per message, like telemetry.

## Device security

- Signed firmware and secure boot; flash encryption for the stored key and Wi-Fi credentials.
- **No remote command channel.** Configuration and updates only by a person with physical access.
- Per-device keys; revoking one key in SpindleSage stops that device.
- HTTPS to the API, with the server certificate checked.

## Phases

| Phase | Work | Exit test |
|---|---|---|
| (a) Simulator | A software device that sends the message above, from simulated vibration with injected faults | API, storage, de-duplication and dashboard work; feature maths matches reference code on synthetic signals |
| (b) Bench | Real device on a shaker or test rig beside a reference IEPE sensor | Velocity and acceleration RMS within ±10% of the reference up to 1 kHz; a 7-day soak with no lost or duplicated messages, no resets |
| (c) Pilot | 1 to 3 machines for 8 weeks or more, with the operators' and the site's consent | Per-machine baselines learned; every alert reviewed by a person |

## Judging vibration

Use **per-machine baselines**: compare a machine with its own normal, not with fixed limits.

ISO 20816-3 (industrial machines) and ISO/TR 17243-1 (machine-tool spindles) describe vibration evaluation zones. Their scope and zone limits were **read only from summaries**, not from the standards themselves. Do not copy zone numbers into SpindleSage without buying and reading the standards; even then, a clip-on magnet mount does not meet their measurement conditions.

## What it will likely miss

- Early bearing wear, whose signs are often above the valid band of a magnet mount.
- Ultrasonic signs (lubrication, very early cracks).
- Impacts above ±16 g, which clip (flagged by `clipped`).
- Anything that does not change vibration at the mounting point.

## Datasets for development

| Dataset | Licence | Note |
|---|---|---|
| Paderborn University bearing data | CC BY-NC 4.0 (**unverified**) | Non-commercial only |
| IMS / NASA bearing run-to-failure | **To confirm** | |
| Case Western Reserve University bearing data | **Unclear** | Do not use until clarified |

No dataset is downloaded as part of this RFC.

## Open questions

1. **Radio and EMC certification** for the target markets (for example CE/RED in Europe, WPC in India, FCC in the US). Using a pre-certified module helps but does not finish it.
2. **EU radio cybersecurity rules** (RED delegated act) and the **Cyber Resilience Act**: do they apply to a device given away or sold, and what do they require?
3. **UN 38.3** transport testing if lithium batteries are used.
4. **Licences:** CERN-OHL-P-2.0 for hardware and Apache-2.0 for firmware is proposed. Owner to confirm.
5. **Safety component?** If documentation or the UI ever says the device "warns" of danger, could it be treated as a safety component? Wording must stay advisory.
6. Who owns the device data on a customer site?

## Rough cost (estimate, unverified)

Per device, in small quantities: sensor and board a few tens of US dollars; with enclosure, magnet and power, roughly 50 to 100 US dollars. A reference IEPE sensor and acquisition for the bench costs far more (hundreds to thousands). These figures are **unverified** estimates from search snippets; get real quotes.

## Not in scope

Firmware, a PCB design, the endpoint and the table are all future work, each needing the owner's approval.
