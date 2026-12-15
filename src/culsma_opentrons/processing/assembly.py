"""Composition only: the session consumes one thermal capability boundary."""

from culsma_opentrons.processing.configuration import ModuleConfigurationInteractor
from culsma_opentrons.instruments.temperature.interactors import TemperatureHoldInteractor
from culsma_opentrons.processing.thermal_router import ThermalHoldRouterInteractor
from culsma_opentrons.instruments.thermocycler.interactors import ThermocyclerHoldInteractor
from culsma_opentrons.instruments.heater_shaker.incubation import HeaterShakerHoldInteractor


class ModuleInteractorAssembler:
    def thermal(self, backend, bindings):
        return ThermalHoldRouterInteractor(backend, bindings, {
            ModuleConfigurationInteractor.temperature: TemperatureHoldInteractor(backend, bindings),
            ModuleConfigurationInteractor.thermocycler: ThermocyclerHoldInteractor(backend, bindings),
            ModuleConfigurationInteractor.heater_shaker: HeaterShakerHoldInteractor(backend, bindings),
        })
