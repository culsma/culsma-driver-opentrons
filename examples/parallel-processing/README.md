# Concurrent module processing through the standalone CLI

These examples use only Culsma and `culsma-opentrons-simulator`; Culsma OS is not
required. They use Opentrons' official virtual Flex backend, not a physical robot.

Each example declares three samples mapped to three separate plates. Two
configured modules process the first two plates together, then process the third.
Each wave has a 15-second hold; the two waves request 30 seconds of hold in total,
not 45. Heating, speed readiness and robot movement are additional phases and are
not measured by the simulator.

```sh
culsma run shake.culs --driver opentrons-simulator \
  --driver-config shake-deck.json --artifacts-dir run-shake
culsma run heat.culs --driver opentrons-simulator \
  --driver-config heat-deck.json --artifacts-dir run-heat
```

Run from this directory after installing a driver version containing this change.
Use a new artifacts directory for each run. `opentrons/evidence.json` contains
`processing` receipts with `round_receipts`: serial load moves, one
`processing_wave` receipt, then serial return moves. Each wave records its module
IDs, member step IDs, requested hold, returned commands and stop results.

The native wave implementation is shared with OS. CLI resolves `agit` and timed
thermal `hold` directly from CULS material references and assigns whole plates to
compatible modules. It never imports OS or changes the scientific material result.
All bound samples on an affected plate must participate, because the module treats
the entire plate. Explicit reference environments (such as the paper's CO2
incubator model) retain their existing path.

With pinned Python API 2.20, Heater-Shaker temperature targets and Temperature
Module targets start without waiting. After all temperatures are ready, shakers
reach speed in sequence and remain running; one shared hold follows. Start/stop
command latency and ramp time are not claimed to be zero. All modules are stopped
before any return movement. A fault triggers best-effort stopping of every started
module, marks the result unknown, and prevents unloading or the next wave.

Reference: [official Heater-Shaker API](https://docs.opentrons.com/python-api/modules/heater-shaker/).
