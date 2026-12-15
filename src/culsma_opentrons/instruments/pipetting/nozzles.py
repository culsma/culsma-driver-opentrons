"""Plan coupled strokes against the loaded SDK geometry and tip-rack inventory."""
from math import isclose

from culsma_opentrons.models import DriverValidationError


def pickup_anchor(rack, used, width):
    """Consume the next contiguous prefix so a count-only restart reproduces the rack."""
    if used < 0 or not 1 <= width <= 8 or used + width > len(rack.wells()) or used % 8 + width > 8:
        raise DriverValidationError("DRV_OT_TIPS_INSUFFICIENT", "Insufficient adjacent tips in the next rack column")
    return rack.wells()[used if width == 8 else used + width - 1]


def aligned_endpoint(backend, addresses):
    if len(addresses) == 1:
        return True
    first = addresses[0]
    if any(a.labware != first.labware for a in addresses):
        return False
    if all(a == first for a in addresses):
        return "centerMultichannelOnWells" in backend.labware[first.labware].quirks
    points = [backend.well(address).bottom().point for address in addresses]
    return all(isclose(p.x, points[0].x, abs_tol=0.01)
               and isclose(p.z, points[0].z, abs_tol=0.01)
               and isclose(p.y, points[0].y - row * 9, abs_tol=0.01)
               for row, p in enumerate(points))


def coupled_stroke(backend, members):
    if len(members) == 1:
        return True
    if any(len(r.aliquots) != 1 for r in members):
        return False
    sources = [r.aliquots[0] for r in members]
    targets = [r.target_address for r in members]
    if any(a.volume_uL != sources[0].volume_uL for a in sources):
        return False
    if any(r.requirements != members[0].requirements for r in members):
        return False
    for i, a in enumerate(sources):
        if any(a.source_address == target for j, target in enumerate(targets) if i != j):
            return False
    return aligned_endpoint(backend, [a.source_address for a in sources]) and aligned_endpoint(backend, targets)


def ordered_members(backend, requests):
    """Reorder independent destinations; retain order for pooling and cross-member dependencies."""
    targets = {r.target_address for r in requests}
    if (len(targets) != len(requests)
            or any(a.source_address in targets and a.source_address != r.target_address
                   for r in requests for a in r.aliquots)):
        return list(range(len(requests)))
    def position(index):
        address = requests[index].target_address
        point = backend.well(address).bottom().point
        return address.labware, round(point.x, 2), -round(point.y, 2)
    return sorted(range(len(requests)), key=position)
