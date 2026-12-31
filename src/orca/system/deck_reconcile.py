"""Keeps each liquid handler's driver deck in step with the labware record, and reports where the two disagree."""

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from cheshire_drivers import DeckLayoutConfig, DeckResourceConfig
from cheshire_drivers.liquid_handler_models import (
    DeckResourceState,
    GetDeckStateRequest,
    InterruptedMove,
    ReconcileDeckOccupancyRequest,
)
from orca.devices.deck_gripper_transporter import DeckGripperTransporter
from orca.devices.devices import DeckLabwareIdentityError, LiquidHandler
from orca.resource_models.device_deck_site import DeviceDeckSite
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.labware_catalog_protocol import LabwareDefinition
from orca.resource_models.labware_placement import LabwarePlacer
from orca.resource_models.labware_staging_bridge import LabwareStagingBridge
from orca.resource_models.location import Location
from orca.resource_models.transporter import Transporter
from orca.state.contents import LabwareContentsLedger
from orca.system.deck_sites import enumerate_deck_sites
from orca.system.device_worlds import DeviceWorlds
from orca.system.registries import LabwareRegistry
from orca.system.system_map import SystemMap

orca_logger = logging.getLogger("orca")


class DeckConflictReason(Enum):
    """Why the ledger and a liquid handler's deck cannot both be right.

    The ledger stays authoritative in every one of these; the operator decides
    which side to correct. Nothing here self-heals.
    """

    SITE_NOT_IN_LAYOUT = "site_not_in_layout"
    """The ledger places it at a site the active deck layout no longer provides."""

    HELD_BY_GRIPPER = "held_by_gripper"
    """The ledger has it in the jaws, which is at no deck site to project to."""

    DRIVER_SITE_DIFFERS = "driver_site_differs"
    """Both place it, at different sites. Something moved it outside orca."""

    MISSING_FROM_DRIVER = "missing_from_driver"
    """The ledger places it on this deck and the driver has it nowhere."""

    UNKNOWN_TO_LEDGER = "unknown_to_ledger"
    """The driver has labware on a deck site that the ledger does not know."""

    INTERRUPTED_MOVE = "interrupted_move"
    """A gripper move raised partway; the driver still names the site it began at."""

    LEDGER_TARGET_OCCUPIED = "ledger_target_occupied"
    """Labware arrived where the ledger already has different labware."""

    CONTENTS_DIFFER = "contents_differ"
    """Both agree where it is and disagree about what is in it. The driver holds
    what orca last projected onto it, so this usually means the driver's session
    was rebuilt underneath us -- but the ledger cannot see a hand either, so
    neither side settles it alone."""


NOTHING_ON_RECORD_WAS_MOVED = (
    "Nothing on record was being moved, so what the gripper holds is unknown. "
    "Look at the gripper and take out anything it holds, then settle the deck with reconcile-deck."
)


@dataclass(frozen=True)
class DeckReconcileConflict:
    """One thing the ledger and the deck disagree about.

    Nothing here can be resolved automatically, so a human is told and the
    record stays as it is. They resolve it by moving the labware's location
    (it moved) or discharging it (it is gone).
    """
    device_name: str
    labware_id: str | None
    labware_name: str | None
    """Both None for an interrupted gripper move that named no labware: nothing on
    record was being moved, and what the gripper holds is unknown."""
    position_id: str
    reason: DeckConflictReason
    driver_site: str | None = None
    """Where the DRIVER has it, in the form its own commands take. None when the
    driver has it nowhere, or when the driver was never asked."""
    blocking_labware_name: str | None = None
    """The labware already recorded at ``position_id``, when an existing record
    is what the two sides disagree over. None for every other reason."""
    detail: str | None = None
    """What the two sides each say, in words, when the reason needs it."""


DeckReconcileConflictListener = Callable[[DeckReconcileConflict], None]


@dataclass(frozen=True)
class DeckComparison:
    """What a liquid handler's driver says its deck holds, against the ledger.

    ``driver_deck_empty`` separates the two ways they disagree. A driver whose
    session was rebuilt reports NOTHING, which is not a disagreement about where
    anything is: it is a deck waiting to be re-declared, and the reconcile does
    that. Anything else is a genuine conflict a human has to settle.
    """
    device_name: str
    driver_deck_empty: bool
    disagreements: tuple[DeckReconcileConflict, ...]
    interrupted_move_labware: str | None = None
    record_deck_empty: bool = False
    """The record has no labware on this deck or in its gripper."""

    @property
    def agrees(self) -> bool:
        """An empty driver deck agrees only with a record that has nothing there either."""
        if self.driver_deck_empty and not self.record_deck_empty:
            return False
        return not self.disagreements


class LiquidHandlerDeckReconcile:
    """Compares, reconciles and projects each liquid handler's driver deck against the labware record."""

    def __init__(
        self, system_map: SystemMap, labware_registry: LabwareRegistry, labware_contents: LabwareContentsLedger,
    ) -> None:
        self._system_map = system_map
        self._labwares = labware_registry
        self._labware_contents = labware_contents
        self._deck_reconcile_conflict_listeners: list[DeckReconcileConflictListener] = []
        self._device_worlds: DeviceWorlds
        self._labware_placer: LabwarePlacer

    def use_worlds_and_placer(self, device_worlds: DeviceWorlds, labware_placer: LabwarePlacer) -> None:
        """Set once by the System: both are built after this object, from its own bound methods."""
        self._device_worlds = device_worlds
        self._labware_placer = labware_placer

    async def compare_lh_deck_occupancy(
        self, device_location: Location,
    ) -> DeckComparison | None:
        """Ask the driver what its deck holds and set it beside the ledger.

        Changes neither side, except to rebuild a world that is only behind
        the record, as its next command would. The ledger stays authoritative
        whatever comes back; this exists so a disagreement can be SEEN before
        the reconcile writes the ledger's answer over the driver's. Returns
        None when the location is not a configured liquid handler, so there is
        nothing to compare.
        """
        device = self._lh_device_for(device_location)
        if device is None:
            return None
        if await device.resolve_deck_config_async() is None:
            return None
        # Under the device lock, like the reconcile: reading the driver and
        # walking the ledger either side of a move in flight invents a
        # disagreement that was never there.
        async with device.lock.held_for("get_deck_state"):
            # A world only behind the record would show its changes as disagreements. A world in doubt is read as it
            # stands: after a no-answer it shows where the driver left a plate.
            await self._device_worlds.bring_up_to_date_unless_in_doubt(device.name)
            state = await device.engine_commands.keep_world(
                "get_deck_state", lambda: device.driver.get_deck_state(GetDeckStateRequest()),
            )
            driver_site_by_name = {
                item.name: item.site
                for item in state.labware
                if item.site is not None and not _is_deck_furniture(item)
            }
            mutex_key = (
                device_location.owner_mutex_id or device_location.position_id
            )
            disagreements = self._deck_disagreements(
                device, mutex_key, driver_site_by_name, state.interrupted_move,
            )
        return DeckComparison(
            device_name=device.name,
            driver_deck_empty=not driver_site_by_name,
            record_deck_empty=not self._record_has_labware_on(device, mutex_key),
            disagreements=tuple(disagreements),
            interrupted_move_labware=(
                state.interrupted_move.labware
                if state.interrupted_move is not None else None
            ),
        )

    def _record_has_labware_on(self, device: LiquidHandler, mutex_key: str) -> bool:
        gripper = device.gripper
        if gripper is not None and gripper.labware is not None:
            return True
        return any(site.labware is not None for site in self._system_map.sites_of(mutex_key))

    def _deck_disagreements(
        self,
        device: LiquidHandler,
        mutex_key: str,
        driver_site_by_name: dict[str, str],
        interrupted: InterruptedMove | None,
    ) -> list[DeckReconcileConflict]:
        """One entry per labware the two models cannot both be right about."""
        device_name = device.name
        prefix = f"{mutex_key}/"
        disagreements: list[DeckReconcileConflict] = []
        ledger_names: set[str] = set()

        # First so the driver-side walk below knows the ledger has this plate:
        # otherwise it reads as one the ledger never heard of.
        gripper = device.gripper
        in_flight = gripper.labware if gripper is not None else None
        if gripper is not None and in_flight is not None:
            ledger_names.add(in_flight.name)
            disagreements.append(DeckReconcileConflict(
                device_name=device_name,
                labware_id=in_flight.id,
                labware_name=in_flight.name,
                position_id=gripper.gripper_position_id,
                reason=DeckConflictReason.HELD_BY_GRIPPER,
                driver_site=driver_site_by_name.get(in_flight.name),
            ))

        for site_loc in self._system_map.sites_of(mutex_key):
            labware = site_loc.labware
            if labware is None:
                continue
            ledger_names.add(labware.name)
            ledger_site = site_loc.position_id[len(prefix):]
            driver_site = driver_site_by_name.get(labware.name)
            if driver_site == ledger_site:
                continue
            disagreements.append(DeckReconcileConflict(
                device_name=device_name,
                labware_id=labware.id,
                labware_name=labware.name,
                position_id=site_loc.position_id,
                reason=(
                    DeckConflictReason.MISSING_FROM_DRIVER if driver_site is None
                    else DeckConflictReason.DRIVER_SITE_DIFFERS
                ),
                driver_site=driver_site,
            ))

        # Reported against the site the DRIVER names: it is the only site
        # either side has for this labware.
        for name, site in driver_site_by_name.items():
            if name not in ledger_names:
                disagreements.append(self._unknown_to_ledger(device_name, name, site))

        if interrupted is not None:
            began_at = interrupted.from_site or interrupted.to_site
            named = interrupted.labware
            disagreements.append(DeckReconcileConflict(
                device_name=device_name,
                labware_id=None if named is None else self._labware_id_or_name(named),
                labware_name=named,
                position_id=f"{prefix}{began_at}",
                reason=DeckConflictReason.INTERRUPTED_MOVE,
                driver_site=interrupted.to_site,
                detail=None if named is not None else NOTHING_ON_RECORD_WAS_MOVED,
            ))
        return disagreements

    def _unknown_to_ledger(
        self, device_name: str, labware_name: str, driver_site: str,
    ) -> DeckReconcileConflict:
        return DeckReconcileConflict(
            device_name=device_name,
            labware_id=self._labware_id_or_name(labware_name),
            labware_name=labware_name,
            position_id=driver_site,
            reason=DeckConflictReason.UNKNOWN_TO_LEDGER,
            driver_site=driver_site,
        )

    def _labware_id_or_name(self, name: str) -> str:
        """The instance id when the ledger knows this labware, else its name.

        An incident about labware the ledger has never heard of still needs
        something to key on, and the driver's name is all there is.
        """
        for labware in self._labwares.labwares:
            if labware.name == name:
                return labware.id
        return name

    async def lh_deck_projection(
        self, device_location: Location,
    ) -> tuple[DeckLayoutConfig, list[DeckResourceConfig]] | None:
        """The layout of a liquid handler's deck and where the ledger places each labware on it.

        Reads only, reports nothing and takes no lock, so a watcher can ask on every command. It leaves out what
        each labware holds: that is a fold of the labware's whole record. None when the location is not a liquid
        handler with a layout.
        """
        device = self._lh_device_for(device_location)
        if device is None:
            return None
        deck_config = await device.resolve_deck_config_async()
        if deck_config is None:
            return None
        return deck_config, await self._ledger_deck_occupancy(device, device_location, deck_config, for_the_driver=False)

    async def _ledger_deck_occupancy(
        self, device: LiquidHandler, device_location: Location, deck_config: DeckLayoutConfig, *, for_the_driver: bool,
    ) -> list[DeckResourceConfig]:
        """Every labware the ledger places on this device's deck sites.

        `for_the_driver` adds what each labware holds and reports what it finds wrong, as a reconcile needs.
        """
        placement_by_site: dict[str, tuple[str, int]] = {
            site_name: (carrier_name, site_index)
            for site_name, carrier_name, site_index in enumerate_deck_sites(deck_config)
        }
        mutex_key = device_location.owner_mutex_id or device_location.position_id
        prefix = f"{mutex_key}/"
        occupancy: list[DeckResourceConfig] = []
        placed_by_name: dict[str, str] = {}
        for site_loc in self._system_map.sites_of(mutex_key):
            placement = placement_by_site.get(site_loc.position_id[len(prefix):])
            labware = site_loc.labware
            if placement is None:
                if labware is not None and for_the_driver:
                    self._report_vanished_site(
                        device, labware, site_loc.position_id,
                    )
                continue
            if labware is None:
                continue
            prior_site = placed_by_name.get(labware.name)
            if prior_site is not None:
                # Instance names are unique by mint; one name at two sites
                # means a corrupted ledger, not an operator layout choice.
                raise DeckLabwareIdentityError(
                    f"reconcile_lh_deck_occupancy: device {device.name} holds "
                    f"labware {labware.name!r} at two sites ({prior_site} and "
                    f"{site_loc.position_id}); the ledger is corrupt."
                )
            catalog_ref = self._deck_catalog_ref(labware, site_loc.position_id)
            if catalog_ref is None:
                continue
            carrier_name, site_index = placement
            occupancy.append(DeckResourceConfig(
                name=labware.name, catalog_ref=catalog_ref,
                parent_id=carrier_name, site_index=site_index,
                well_state=await labware.driver_well_state(await device.effective_mode()) if for_the_driver else None,
                definition=await self._deck_definition(labware),
            ))
            placed_by_name[labware.name] = site_loc.position_id
            if for_the_driver:
                await self._report_contents_divergence(
                    device, labware, site_loc.position_id,
                )
        held = await self._held_plate_occupancy(
            device, prefix, placement_by_site, occupancy, for_the_driver=for_the_driver,
        )
        if held is not None:
            occupancy.append(held)
        return occupancy

    async def reconcile_lh_deck_occupancy(self, device_location: Location) -> None:
        """Reconcile a liquid handler's driver deck occupancy to the engine ledger.

        The driver deck is a projection: carriers come from the deck config;
        occupancy is whatever the ledger says sits on this device's deck sites
        (residents and transient, keyed by ``template_name`` exactly as
        ``move_plate`` names them). A cleared resident is NOT resurrected on reboot:
        occupancy follows the ledger, not the workflow's REUSE_EXISTING declarations.

        Invariant relied on (covered by the resident-reagent pipetting tests): the
        engine ledger mirrors the driver deck, so a full reconcile reconstructs the
        true state. No-ops for non-LiquidHandler / unconfigured devices.

        Constraint: this is a deck-wide clear+rebuild. Volumes AND tips come from
        the contents ledger, so a pipetted occupant keeps its current volumes and
        a picked rack its remaining tips. There is no fallback to what the
        template declared: that declaration is the ledger's opening entry and
        nothing else, so a half-used rack is never re-pushed as a full one.
        """
        device = self._lh_device_for(device_location)
        if device is None:
            return
        # Not `_deck_world_layout`: a layout made here is filled right below, so it owes nothing.
        laid_out = await device.deck_world_layout()
        if laid_out is None:
            return
        deck_config, _just_configured = laid_out
        # Hold the device lock so the snapshot-then-replace is atomic against
        # move/place/pick and other reconciles (else a stale snapshot drops a plate).
        async with device.lock.held_for("deck reconcile"):
            occupancy = await self._ledger_deck_occupancy(device, device_location, deck_config, for_the_driver=True)
            request = ReconcileDeckOccupancyRequest(resources=occupancy)
            await device.engine_commands.keep_world(
                "reconcile_deck_occupancy", lambda: device.driver.reconcile_deck_occupancy(request),
            )

    async def _held_plate_occupancy(
        self,
        device: LiquidHandler,
        prefix: str,
        placement_by_site: dict[str, tuple[str, int]],
        declared: list[DeckResourceConfig],
        *,
        for_the_driver: bool,
    ) -> DeckResourceConfig | None:
        """How to declare a plate this device's own gripper is holding, if at all.

        The jaws are at no deck site and a deck addresses labware by site, so
        the only site a projection can name is the one the move began at. That
        is also what the driver's own interrupted-move report names, so the two
        models say the same thing rather than one of them losing the plate: a
        rebuild that dropped it left the next retry naming a plate the driver
        no longer had.

        None when there is no such site to name -- nothing recorded the origin,
        the layout no longer provides it, or the site walk has already declared
        that site or that name. The operator is told, because only they can say
        where the plate really is.
        """
        gripper = device.gripper
        in_flight = gripper.labware if gripper is not None else None
        if gripper is None or in_flight is None:
            return None
        origin = gripper.picked_from_position_id
        site_name = (
            origin[len(prefix):] if origin is not None and origin.startswith(prefix)
            else None
        )
        placement = placement_by_site.get(site_name) if site_name is not None else None
        catalog_ref = self._deck_catalog_ref(in_flight, gripper.gripper_position_id)
        taken = {(entry.parent_id, entry.site_index) for entry in declared}
        if (
            placement is None
            or catalog_ref is None
            or placement in taken
            or in_flight.name in {entry.name for entry in declared}
        ):
            if not for_the_driver:
                return None
            orca_logger.warning(
                "reconcile_lh_deck_occupancy: %s gripper is holding %s, and there is "
                "no deck site to declare it at, so the driver no longer has it. Put "
                "the plate somewhere real with edit-labware-location, or discharge it.",
                device.name, in_flight.name,
            )
            self.notify_deck_reconcile_conflict(DeckReconcileConflict(
                device_name=device.name,
                labware_id=in_flight.id,
                labware_name=in_flight.name,
                position_id=gripper.gripper_position_id,
                reason=DeckConflictReason.HELD_BY_GRIPPER,
            ))
            return None
        carrier_name, site_index = placement
        return DeckResourceConfig(
            name=in_flight.name, catalog_ref=catalog_ref,
            parent_id=carrier_name, site_index=site_index,
            well_state=await in_flight.driver_well_state(await device.effective_mode()) if for_the_driver else None,
            definition=await self._deck_definition(in_flight),
        )

    async def _report_contents_divergence(
        self, device: LiquidHandler, labware: LabwareInstance, position_id: str,
    ) -> None:
        """Say so when the driver's last report and the record disagree.

        Raised at reconcile rather than on every projection: reconcile is what
        runs after the events that cause it (a boot, a reconnect), and a report
        on every move would be noise nobody reads.
        """
        divergence = await self._labware_contents.divergence(labware.ref)
        if divergence is None:
            return
        orca_logger.warning(
            "contents divergence on %s: %s", device.name, divergence.describe(),
        )
        self.notify_deck_reconcile_conflict(DeckReconcileConflict(
            device_name=device.name,
            labware_id=labware.id,
            labware_name=labware.name,
            position_id=position_id,
            reason=DeckConflictReason.CONTENTS_DIFFER,
            detail=divergence.describe(),
        ))

    def add_deck_reconcile_conflict_listener(
        self, listener: DeckReconcileConflictListener,
    ) -> None:
        self._deck_reconcile_conflict_listeners.append(listener)

    def notify_deck_reconcile_conflict(self, conflict: DeckReconcileConflict) -> None:
        for listener in self._deck_reconcile_conflict_listeners:
            listener(conflict)

    async def project_labware_on_lh_decks(
        self, labware: LabwareInstance, *locations: Location,
    ) -> None:
        """Make each liquid-handler deck these locations touch agree about ONE
        labware, and touch nothing else standing on it.

        The narrow counterpart to `reconcile_lh_decks`. Whoever calls this knows
        which labware changed, so the driver hears about that one: correcting a
        tip count on one rack does not destroy and re-create every neighbour,
        which on a live instrument is a burst of wire commands about labware
        nobody asked to touch, and which on a partial failure leaves the deck
        half-projected with nothing to roll back to.

        Where it sits comes from the device's slots, not the position ledger: the
        placement chokepoint writes the slots first and the ledger last, so
        mid-placement the slots are the ones telling the truth. A labware no slot
        on that deck holds is taken off the driver.
        """
        projected: set[str] = set()
        for location in locations:
            device = self._lh_device_for(location)
            if device is None or device.name in projected:
                continue
            projected.add(device.name)
            await self._agree_about_one_labware(labware, device, location)

    async def _agree_about_one_labware(
        self, labware: LabwareInstance, device: LiquidHandler, device_location: Location,
    ) -> None:
        """Push one labware's presence or absence onto one liquid handler's deck.

        A world that owes a rebuild has nothing for a delta to land on, so it is rebuilt whole now. A labware on the
        device endpoint rather than a named deck site has no site to project it at, so the deck is rebuilt.
        """
        deck_config = await self._deck_world_layout(device)
        if deck_config is None:
            return
        if await self._device_worlds.owes_a_rebuild(device):
            await self._device_worlds.bring_up_to_date(device.name)
            return
        site_loc = self._deck_site_holding(device_location, labware)
        if site_loc is None:
            await device.retract_deck_labware(labware)
            return
        site = site_loc.resource
        if not isinstance(site, DeviceDeckSite):
            await self._labware_placer.deck_rebuilt(device_location)
            return
        if site.driver_site not in {name for name, _, _ in enumerate_deck_sites(deck_config)}:
            self._report_vanished_site(device, labware, site_loc.position_id)
            return
        catalog_ref = self._deck_catalog_ref(labware, site_loc.position_id)
        if catalog_ref is None:
            return
        await device.project_deck_labware(
            labware, at=site.driver_site, catalog_ref=catalog_ref,
            well_state=await labware.driver_well_state(await device.effective_mode()),
            definition=await self._deck_definition(labware),
        )

    async def _deck_world_layout(
        self, device: LiquidHandler,
    ) -> DeckLayoutConfig | None:
        """The layout this driver world holds, laying its carrier skeleton out
        the first time. None when the device declares no layout.

        One question, one answer: the occupancy a caller then pushes is computed
        from the layout the driver world actually has, so it can never land at
        carriers the driver does not hold.

        A world configured from scratch holds no occupancy, so it owes a rebuild.
        """
        laid_out = await device.deck_world_layout()
        if laid_out is None:
            return None
        deck_config, just_configured = laid_out
        if just_configured:
            self._device_worlds.mark(device.name, await device.effective_mode())
        return deck_config

    def _deck_site_holding(
        self, device_location: Location, labware: LabwareInstance,
    ) -> Location | None:
        """The site of ``device_location``'s device whose slot holds this
        labware, or None."""
        mutex_key = device_location.owner_mutex_id or device_location.position_id
        for site_loc in self._system_map.sites_of(mutex_key):
            if site_loc.labware is labware:
                return site_loc
        return None

    async def _deck_definition(self, labware: LabwareInstance) -> LabwareDefinition | None:
        """The geometry a deck needs for a labware with no PyLabRobot definition; None for every other labware."""
        try:
            template = self._labwares.get_labware_template(labware.template_name)
        except KeyError:
            return None
        return await template.described_definition()

    def _deck_catalog_ref(
        self, labware: LabwareInstance, position_id: str,
    ) -> str | None:
        """The catalog reference a deck projection needs, or None when this
        labware cannot be modeled on a driver deck."""
        try:
            template = self._labwares.get_labware_template(labware.template_name)
        except KeyError:
            # A persisted resident can outlive its template (renamed or removed
            # in a rebuild); skip + warn so lazy-init never wedges.
            orca_logger.warning(
                "deck projection: labware at %s references unregistered template "
                "%r; skipping (deck cannot model it).",
                position_id, labware.template_name,
            )
            return None
        # labware_type may be a non-str PLR factory callable, not a catalog key;
        # only the string form can seed a deck resource.
        catalog_ref = getattr(template, "labware_type", None)
        if not isinstance(catalog_ref, str):
            return None
        return catalog_ref

    def _report_vanished_site(
        self, device: LiquidHandler, labware: LabwareInstance, position_id: str,
    ) -> None:
        """No automatic answer for a site the layout no longer provides: keep
        the record, tell a human, never guess or drop."""
        orca_logger.warning(
            "deck projection: %s holds %s at %s but the active deck layout no "
            "longer provides that site; the labware cannot be projected to the "
            "driver until an operator relocates or discharges it.",
            device.name, labware.name, position_id,
        )
        self.notify_deck_reconcile_conflict(DeckReconcileConflict(
            device_name=device.name,
            labware_id=labware.id,
            labware_name=labware.name,
            position_id=position_id,
            reason=DeckConflictReason.SITE_NOT_IN_LAYOUT,
        ))

    async def _rebuild_world(self, device: LiquidHandler | Transporter) -> bool:
        """Make a device's world in the mode in force match the record: a handler's deck, an arm's seeds."""
        if isinstance(device, LiquidHandler):
            await self._labware_placer.deck_rebuilt(self._system_map.get_resource_location(device.name))
            return True
        return await device.rebuild_world_from(self._system_map.locations)

    async def _every_world_goes_stale(self) -> None:
        await self._device_worlds.mark_every_deck_and_other_world()

    async def reconcile_lh_decks(self, *locations: Location) -> None:
        """Reconcile each distinct liquid-handler deck these locations sit on.

        A move between two sites of ONE deck is a single reconcile: the
        projection is deck-wide, so a second call would re-send what the first
        just sent, and on hardware that is a real clear-and-rebuild sequence.
        """
        reconciled: set[str] = set()
        for location in locations:
            device = self._lh_device_for(location)
            if device is None or device.name in reconciled:
                continue
            reconciled.add(device.name)
            await self._labware_placer.deck_rebuilt(location)

    def _lh_device_for(self, location: Location) -> LiquidHandler | None:
        """Resolve the LiquidHandler behind a flat site, a bridge-backed
        single-slot site, its own gripper's jaws, or the device's mutex Location; None otherwise."""
        resource = location.resource
        if isinstance(resource, (DeviceDeckSite, LabwareStagingBridge, DeckGripperTransporter)):
            device = resource.device
        else:
            sites = self._system_map.sites_of(location.position_id)
            first = sites[0].resource if sites else None
            device = (
                first.device
                if isinstance(first, (DeviceDeckSite, LabwareStagingBridge))
                else None
            )
        return device if isinstance(device, LiquidHandler) else None


def _is_deck_furniture(item: DeckResourceState) -> bool:
    """True for a fixture the machine was built with, not labware anyone moved.

    ``get_deck_state().labware`` is an occupancy list, so a driver reports
    fixed fixtures such as a trash or carriers. The ledger never holds those, and
    without this every compare on such a machine invents a conflict per
    fixture. ``category`` is what tells them apart.
    """
    category = (item.category or "").lower()
    return category == "trash" or category.endswith("carrier")
