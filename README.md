# Culsma driver for Opentrons

Developer design is maintained in the [Culsma design workspace](../culsma-design/architecture/automation/README.md); repository documentation describes use and validation of this package.

This driver connects the Culsma CLI to the Opentrons Python simulator. Pipetting and supported plate movements run through the official simulator. Reference device models supply centrifugation and incubation for the [whole-blood automation benchmark](https://github.com/culsma/culsma/tree/v1.0.11/benchmarks/automation/whole-blood-lps-rbc). The benchmark records simulated actions and device feedback. Use this distribution for software simulation.

For language and OS workflow verification, deck configuration can opt into
`"simulation_requirements": ["spread", "aseptic"]`. These symbolic models assume
surface distribution and aseptic handling. They do not predict coverage,
contamination, sterility or biological outcomes. Receipts record each assumption,
the model revision and `evidence_scope="symbolic_simulation"`. The official
simulator still checks the underlying liquid transfer and module operations.
Both standalone and OS execution use the configured models. Omitting the option
preserves the original device capability checks. Unknown model names are rejected.

The repository is named `culsma-driver-opentrons`. The Python distribution used for the benchmark is `culsma-opentrons-simulator` 0.1.0 and its CLI driver name is `opentrons-simulator`.

## Install and test

From this checkout, create a Python 3.11 environment and install the Culsma core used for the automation evaluation and the driver with its test dependencies.

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install 'culsma==1.0.11' 'lark==1.3.1' '.[dev]'
python -m pytest -q
```

For the paper, the [benchmark README](https://github.com/culsma/culsma/blob/main/benchmarks/automation/README.md) gives the program, deck configuration, dependency installation instructions, a shared reproduction command and checks on the resulting records. The [examples](examples/) provide smaller inputs and workstation configurations. The [standalone tests](tests/standalone/) exercise driver registration, device requests, capability checks and execution feedback.

Distributed under the [Apache License 2.0](LICENSE).

## Multiple processing modules (development branch)

[Standalone CLI examples](examples/parallel-processing/) demonstrate three plates
on two configured modules, with automatic loading, concurrent treatment and
capacity-based subsequent waves. Native Heater-Shaker orbital shaking, heated
shaking and thermal holds, and Temperature Module holds share one processing
implementation between CLI and OS. Independent CULS steps remain ordered.
This does not add concurrent reference centrifuges or reference incubators.

The installed API remains 2.20. Every wave waits for readiness, holds once and
stops all treatment before unloading. Command latency, ramp times and physical
performance are not established by simulation. Failed waves retain uncertain
results and do not dispatch the next wave. Development tests and CLI evidence do
not mean this branch has been released or installed remotely.

### Culsma OS integration

The optional `culsma_opentrons.integrations.culsma_os` package owns OS request
conversion and device factories. It registers `opentrons-simulator` in
`culsma.os_devices` and `os-opentrons-simulator` in `culsma.program_executors`.
The standalone `opentrons-simulator` executor continues to work without OS.
OS discovers the installed plugin; it does not contain an Opentrons adapter.

## Code organization (development branch)

Instrument implementations follow the Hamilton driver's ownership structure:

```text
src/culsma_opentrons/
├── instruments/
│   ├── pipetting/        Transfer planning, mixing, nozzles and transfer methods
│   ├── magnet/           Magnetic separation, release and transfer access
│   ├── centrifuge/       Reference centrifuge configuration and simulation
│   ├── incubator/        Reference environmental incubation
│   ├── heater_shaker/    Orbital shaking and heated holds
│   ├── plate_transport/  Labware moves, docks and persistent motion state
│   ├── temperature/      Native Temperature Module holds
│   └── thermocycler/     Native Thermocycler holds and lid access
├── processing/           Shared module configuration, thermal routing and waves
├── standalone/           Independent language CLI adapter
├── integrations/culsma_os/  Optional OS adapter and plugin factories
├── operations/           Common typed operation contracts
├── layout/               Shared deck layout profiles
├── assembly.py           Session composition
├── session.py            Shared execution lifecycle and feedback
├── backend.py            Official simulator API boundary
└── config.py, models.py, binding.py, …  Shared configuration and data contracts
```

The former `modules/`, `motion/`, `centrifuge/` and root pipetting paths remain
explicit compatibility exports. Their implementations live only in the new
owners; internal callers use those owners directly. Plugin names, standalone
CLI contracts and workstation configuration formats remain unchanged.
`tests/test_instrument_architecture.py` checks these boundaries and old imports.
