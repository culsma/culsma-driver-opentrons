"""Liquid addresses from the exact definitions loaded into the simulated deck."""


class LiquidPositions:
    roles = {'wellPlate': 'plate', 'tubeRack': 'tube', 'reservoir': 'reservoir'}

    @classmethod
    def kinds(cls, definition):
        category = definition['metadata']['displayCategory']
        if category in cls.roles:
            return {well: cls.roles[category] for well in definition['wells']}
        # Loaded blocks and adapters can contain plate wells or tubes. Empty
        # adapters and non-liquid accessories do not expose liquid positions.
        if category not in ('aluminumBlock', 'adapter'):
            return {}
        result = {}
        for group in definition['groups']:
            role = cls.roles.get(group['metadata'].get('displayCategory'))
            if role:
                for well in group['wells']:
                    if definition['wells'][well]['totalLiquidVolume'] > 0:
                        result[well] = role
        return result
