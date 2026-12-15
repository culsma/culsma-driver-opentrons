


class ModuleConfigurationInteractor:
    heater_shaker = "heaterShakerModuleV1"
    temperature = "temperature module gen2"
    magnetic = "magnetic module gen2"
    magnetic_block = "magneticBlockV1"
    thermocycler = "thermocyclerModuleV2"
    module_drivers = {
        temperature: ("temperature", ("thermal_hold",)),
        thermocycler: ("temperature", ("thermal_hold",)),
        heater_shaker: ("shaker", ("orbital_shake", "thermal_hold")),
        magnetic: ("magnet", ("magnetic_separation",)),
        magnetic_block: ("magnet", ("magnetic_separation",)),
    }

    def parse(self, raw, robot_type="OT-2"):
        if not isinstance(raw, dict):
            raise ValueError("modules must be an object")
        result = {}
        for name, spec in raw.items():
            if (not isinstance(name, str) or not name or not isinstance(spec, dict)
                    or not self.valid_fields(spec, robot_type)
                    or spec["model"] not in self.module_drivers
                    or not isinstance(spec["slot"], str)
                    or spec["slot"] not in ({f"{r}{c}" for r in "ABCD" for c in range(1, 4)}
                        if robot_type == "Flex" else {str(n) for n in range(1, 12)})):
                raise ValueError("Named supported module placements are required")
            if robot_type == "Flex":
                columns = ("1", "3") if spec["model"] in {self.heater_shaker, self.magnetic_block} else ("1",)
                if (spec["model"] not in {self.temperature, self.heater_shaker, self.magnetic_block} or name.startswith("@")
                        or ":" in name or not spec["slot"].endswith(columns)):
                    raise ValueError("Unsupported named Flex module or placement")
                if spec["model"] == self.heater_shaker and spec["adapter"] != "opentrons_96_flat_bottom_adapter":
                    raise ValueError("Flex Heater-Shaker requires the standalone flat-bottom adapter")
            if spec["model"] == self.magnetic_block:
                from math import isfinite
                height = spec["aspirate_height_mm"]
                slots = {f"{r}{c}" for r in "ABCD" for c in range(1,4)} - {"A3", spec["slot"]}
                if (robot_type != "Flex" or type(height) not in {int, float} or not isfinite(height)
                        or not 0 < height < 40 or spec["release_destination"] not in slots):
                    raise ValueError("Magnetic Block requires Flex, supported aspiration height and release deck slot")
            if spec["model"] == self.thermocycler:
                self.validate_lid_settings(spec)
            if spec["model"] == self.thermocycler and spec["slot"] != "7":
                raise ValueError("OT-2 Thermocycler requires slots 7,8,10,11 with anchor 7")
            if robot_type != "Flex" and spec["model"] == self.heater_shaker and spec["slot"] not in {"1", "3", "4", "6", "7", "10"}:
                raise ValueError("Unsupported OT-2 Heater-Shaker slot")
            if spec["model"] == self.magnetic:
                from math import isfinite
                for field, maximum in (("engage_height_mm", 25), ("aspirate_height_mm", 14.78)):
                    value = spec[field]
                    if type(value) not in {int, float} or not isfinite(value) or not 0 < value < maximum:
                        raise ValueError("Explicit supported magnetic heights are required")
            result[name] = dict(spec)
        return result

    def valid_fields(self, spec, robot_type):
        required = {"model", "slot"}
        model = spec.get("model")
        if model == self.magnetic:
            required |= {"engage_height_mm", "aspirate_height_mm"}
        elif model == self.magnetic_block:
            required |= {"aspirate_height_mm", "release_destination"}
        elif model == self.heater_shaker and robot_type == "Flex":
            required.add("adapter")
        optional = {"lid_temperature_celsius", "keep_lid_closed"} if model == self.thermocycler else set()
        return required <= set(spec) and not set(spec) - required - optional

    def validate_lid_settings(self, spec):
        from math import isfinite
        if "lid_temperature_celsius" in spec:
            value = spec["lid_temperature_celsius"]
            if type(value) not in {int, float} or not isfinite(value) or not 37 <= value <= 110 or int(value) != value:
                raise ValueError("Thermocycler heated lid requires integral 37-110C")
        if type(spec.get("keep_lid_closed", False)) is not bool:
            raise ValueError("keep_lid_closed must be boolean")

    def labware(self, spec, modules):
        if (not isinstance(spec, dict) or not isinstance(spec.get("module"), str)
                or spec["module"] not in modules or not isinstance(spec.get("load_name"), str)):
            raise ValueError("Module labware requires load_name and a configured module")
        if modules[spec["module"]]["model"] == self.heater_shaker:
            if (set(spec) != {"load_name", "module", "adapter"}
                    or spec["adapter"] != "opentrons_96_flat_bottom_adapter"
                    or spec["load_name"] != "nest_96_wellplate_200ul_flat"):
                raise ValueError("Heater-Shaker currently requires the flat-bottom adapter and NEST 200uL plate")
            if modules[spec["module"]].get("adapter", spec["adapter"]) != spec["adapter"]:
                raise ValueError("Labware adapter differs from the configured module adapter")
        elif modules[spec["module"]]["model"] == self.magnetic_block:
            if set(spec) != {"load_name", "module"} or spec["load_name"] != "nest_96_wellplate_2ml_deep":
                raise ValueError("Magnetic Block profile requires the NEST 2mL deep plate")
        elif modules[spec["module"]]["model"] == self.magnetic:
            if set(spec) != {"load_name", "module"} or spec["load_name"] != "nest_96_wellplate_100ul_pcr_full_skirt":
                raise ValueError("Magnetic profile requires the NEST 100uL PCR plate")
        elif modules[spec["module"]]["model"] == self.thermocycler:
            if set(spec) != {"load_name", "module"} or spec["load_name"] not in {"nest_96_wellplate_100ul_pcr_full_skirt", "opentrons_96_wellplate_200ul_pcr_full_skirt"}:
                raise ValueError("Thermocycler requires a supported 100uL or 200uL full-skirt PCR plate")
        elif set(spec) != {"load_name", "module"} or not spec["load_name"]:
            raise ValueError("Temperature Module labware requires load_name and module")
        return dict(spec)

    def validate_placements(self, tiprack, labware, modules, robot_type="OT-2"):
        slots = [tiprack["slot"], *(s["slot"] for s in labware.values() if "slot" in s)]
        for spec in modules.values():
            slots.extend(("7", "8", "10", "11") if spec["model"] == self.thermocycler else (spec["slot"],))
        if len(slots) != len(set(slots)):
            raise ValueError("Deck slots must be unique")
        for spec in modules.values():
            if spec["model"] == self.magnetic_block and spec["release_destination"] in slots and not any(
                    item.get("slot") == spec["release_destination"] and item["load_name"] == "nest_96_wellplate_2ml_deep" for item in labware.values()):
                raise ValueError("Magnetic Block release destination must initially be empty")
        owners = [s["module"] for s in labware.values() if "module" in s]
        if len(owners) != len(set(owners)):
            raise ValueError("A module can hold only one configured labware")
        for spec in modules.values():
            if spec["model"] != self.heater_shaker or robot_type == "Flex":
                continue
            slot = int(spec["slot"])
            row, col = divmod(slot - 1, 3)
            adjacent = {str(n) for n in range(1, 12)
                        if abs((n - 1) // 3 - row) + abs((n - 1) % 3 - col) == 1}
            if adjacent & set(slots):
                raise ValueError("This Heater-Shaker profile requires empty adjacent deck slots")

    def capabilities(self, modules, labware, docks=None):
        result = {}
        for name, spec in modules.items():
            _, operations = self.module_drivers[spec["model"]]
            for operation in operations:
                result.setdefault(operation, {})[name] = {
                    "labware": [key for key, location in labware.items() if location.get("module") == name],
                }
        for dock in (docks or {}).values():
            module = dock["module_id"]
            _, operations = self.module_drivers[modules[module]["model"]]
            for operation in operations:
                result[operation][module]["labware"] = list(dock["labware"])
                if operation in {"thermal_hold", "orbital_shake"}:
                    result[operation][module].update(plates_per_round=1, round_exchange="os_dock")
                    result[operation][module]['parallel_processing'] = True
        for name, spec in modules.items():
            if spec["model"] == self.magnetic_block:
                result["magnetic_separation"][name]["release_destination"] = spec["release_destination"]
        for name, spec in modules.items():
            if spec["model"] == self.thermocycler:
                result["thermal_hold"][name]["temperature_range_celsius"] = [4, 99]
            elif spec["model"] == self.heater_shaker:
                result["orbital_shake"][name]["default_motion"] = "orbital"
                result["orbital_shake"][name]["environment_conditions"] = {
                    "thermal": {"unit": "C", "minimum": 37, "maximum": 95}
                }
        return result
