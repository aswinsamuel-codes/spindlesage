# Demo guide

A three-minute walkthrough: a machine overheats, the agent explains what it found, and a person decides what happens. All data is simulated.

The demo never calls a paid AI and never sends phone alerts, whatever `SPINDLESAGE_*` variables are set. It uses the free rule engine, a temporary database and throwaway keys.

## Before you start

Build the dashboard once, and again whenever its code changes:

```bash
uv sync
cd apps/dashboard && npm ci && npm run build && cd ../..
```

Then start a clean demo:

```bash
uv run python scripts/demo.py
```

It prints the dashboard address and two temporary keys: one for Alice, a technician, and one for Carol, a maintenance lead. Open the dashboard in two separate tabs and sign in as Alice in one and Carol in the other. Each tab keeps its own sign-in. Everything is deleted when you press Ctrl+C.

## Walkthrough

| Time | Do | Say |
|---|---|---|
| 0:00 | As Alice, show the **Machines** page | "This is a simulated CNC cell. One machine has raised an alarm." |
| 0:20 | Open the alarmed machine and point at the temperature chart | "The spindle has been getting hotter for over an hour." |
| 0:45 | Click **Get recommendation** | "The agent gathers sensor data, repair history and manual sections, then proposes an action." |
| 1:10 | Click a `HIST` citation | "Every claim links to its evidence. The spindle bearings were replaced recently, and it ran warm afterwards." |
| 1:40 | As Carol, open **Approvals** and approve with a note | "The agent can't act. A maintenance lead decides, and nobody can approve their own request." |
| 2:15 | Open **Audit trail** | "Every step is recorded in a hash chain that detects edited or deleted records." |
| 2:35 | Close | "It only recommends. There is no code path that controls a machine." |

## Questions you may get

- **Is this an LLM?** Not in this demo. It uses the rule-based engine, which is free and repeatable. A Claude engine is built in, but it hasn't been evaluated yet.
- **Is the data real?** No. Telemetry comes from a simulator, and the failure-risk model is trained on the synthetic AI4I 2020 dataset.
- **How good is it?** On 100 simulated cases the rule engine was right 91% of the time and detected 78% of faults. Without the commanded speed it misses speed drift. With it, simulated drifts are found, but the simulator's drift is exactly what the rule looks for, so that result says little about real spindles. See the [experiment log](../research/experiment-log.md).
- **What happens if the agent invents a source?** A guard checks every citation. If one doesn't exist, the output is rejected and the rule engine takes over.

## Other scenarios

```bash
uv run python scripts/demo.py --scenario torque_spike
```

Choose from `healthy`, `spindle_overheat`, `torque_spike`, `speed_drift` and `sensor_flatline`.

### Speed drift

```bash
uv run python scripts/demo.py --scenario speed_drift
```

Open `cnc-sim-01`. The **Spindle speed check** shows the measured and commanded speed, the deviation in percent, and a "Speed drift" status. Ask for a recommendation: it proposes an inspection of the spindle drive at the next stop, citing `ANO-1` and the speed-control manual. Say: "It compares the speed the spindle was told to hold with the speed it runs at. On a real machine it only runs when we know the command includes the operator's override; otherwise it says it is not checking."

## The wall screen

In a third tab, sign in with either key and click **Wall screen**. It shows each machine and its leak camera in large text, for a screen on the workshop wall. On a real site, use a `viewer` key for it. The demo has no camera, so it shows "No leak camera".
