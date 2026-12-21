"""Driver-owned OS factories; standalone execution has no dependency on these."""
from culsma_os.device_manager.models import DeviceConfigurationSnapshot, ExecutionFeedbackCapabilities
from culsma_os.driver_framework.interactors import NormalizedReceiptInteractor
from culsma_os.bootstrap import OSApplicationFactory


class OpentronsSessionFactory:
    """Compose OS DTOs from the plugin's public session description."""

    def build_workspace_state_reader(self):
        from .workspace_state import OpentronsWorkspaceStateReader
        return OpentronsWorkspaceStateReader()

    def build_layout_reader(self):
        try:
            from culsma_opentrons.layout.interactors import ConfiguredLayoutInteractor
            from culsma_opentrons.layout.repository import FileLayoutConfigurationRepository
        except ImportError:
            return None  # Older execution plugins remain usable without this optional reader.
        return ConfiguredLayoutInteractor(FileLayoutConfigurationRepository())

    def execution_implementations(self):
        from culsma_os.driver_framework.execution_mode import SimulationExecutionImplementation
        from culsma_opentrons.plugin import SimulatorSessionFactory
        options = getattr(SimulatorSessionFactory, 'execution_options', None)
        if options is None:
            return (SimulationExecutionImplementation('opentrons', 'Opentrons official simulator', self.build_selected),)
        return tuple(SimulationExecutionImplementation(v['simulator'], v['label'], self.build_selected)
                     for v in options())

    def legacy_execution_selection(self, configuration):
        return {'mode': configuration.get('mode', 'simulation'), 'simulator': 'opentrons'}

    def configuration_for_execution(self, configuration, selection):
        from copy import deepcopy
        value = deepcopy(configuration)
        value.pop('execution_selection', None)
        if 'mode' in value:
            value['mode'] = selection.mode.value
        return value

    def build(self, context):
        from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor
        return ExecutionSelectionInteractor().build(self, context)

    def build_selected(self, context, selection):
        from .adapters import OpentronsExecutionAdapter, OpentronsSessionAdapter

        import json
        configuration = self.configuration_for_execution(json.loads(context.config_path.read_text()), selection)
        session = OpentronsSessionAdapter().create(
            configuration, context.artifacts_dir,
            state_dir=getattr(context, "device_state_dir", None))
        try:
            description = session.describe_session()
            supported = getattr(description, "transfer_requirements", ())
            details = {}
            limits = getattr(session, "transfer_limitations", None)
            if limits is not None and hasattr(DeviceConfigurationSnapshot, "transfer_limitations"):
                from culsma_os.device_manager.models import LimitationStatus, TransferLimitation
                details["transfer_limitations"] = tuple(
                    TransferLimitation(item.requirement, LimitationStatus(item.status.value), item.reason)
                    for item in limits(supported))
            snapshot = DeviceConfigurationSnapshot(
                description.device_id,
                description.mode,
                description.configuration_revision,
                description.shared_resources,
                supports_transfer=True,
                transfer_requirements=supported, **details,
                transfer_selection_capabilities=getattr(session, "transfer_selection_capabilities", lambda: ())(),
                motion_capabilities=getattr(description, "motion_capabilities", {}),
                consumable_capacities=description.consumable_capacities,
                labware_geometries=description.labware_geometries,
                transfer_channels=description.transfer_channels,
                processing_capabilities=description.processing_capabilities,
                instrument_drivers=getattr(session, "instrument_drivers", lambda: None)(),
                feedback_capabilities=(ExecutionFeedbackCapabilities(description.feedback_completion_units)
                    if getattr(description, "feedback_completion_units", None) is not None else None),
            )
            return (
                OpentronsExecutionAdapter(session, description=description, labware=configuration.get("labware")),
                snapshot,
                description.positions,
                description.capacities,
                NormalizedReceiptInteractor(getattr(session, "fault_mapper", None), fault_schema=2),
            )
        except BaseException:
            session.close()
            raise


class OpentronsProgramExecutorFactory:
    """Explicit OS-hosted CLI entry; the installed standalone plugin keeps its name."""
    def build(self):
        from culsma_os.program_manager.interactors.language_entry import LanguageProgramInteractor
        return LanguageProgramInteractor(OSApplicationFactory().build_program_runner(),
                                         device_driver_name='opentrons-simulator')
