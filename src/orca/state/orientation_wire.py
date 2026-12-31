from cheshire_drivers.plate_side import PlateOrientation, PlateSide


def wire_orientation(orientation: PlateOrientation | None) -> tuple[bool | None, PlateSide | None]:
    """``turned`` and ``held_by`` as the wire sends them: turned is None in a gripper, both are None when unknown."""
    if orientation is None:
        return None, None
    if orientation.held_by is not None:
        return None, orientation.held_by
    return orientation.turned, None
