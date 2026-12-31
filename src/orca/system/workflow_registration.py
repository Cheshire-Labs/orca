from collections.abc import Iterable

from orca.resource_models.labware import LabwareTemplate
from orca.system.system_interface import ISystem
from orca.workflow_models.method_template import MethodTemplate
from orca.workflow_models.workflow_templates import WorkflowTemplate


class LabwareTemplateConflictError(ValueError):
    """A labware name is declared as two different kinds of labware."""

    def __init__(self, registered: LabwareTemplate, registered_by: str, declared: LabwareTemplate, declared_by: str) -> None:
        super().__init__(
            f"Labware '{declared.name}' is {registered.kind} in {registered_by} and {declared.kind} in "
            f"{declared_by}. A labware name is one kind of labware for the whole lab, and submitting a workflow "
            f"never changes it. Give the labware another name. To change the kind instead, edit every workflow "
            f"file that uses the name, then reload the runtime."
        )


def _labware_templates_of(workflow: WorkflowTemplate) -> list[LabwareTemplate]:
    return [thread.labware_template for thread in (*workflow.thread_templates, *workflow.bundled_threads)]


def _declarer_of(workflows: Iterable[WorkflowTemplate], labware_name: str) -> str:
    declaring = next((wf.name for wf in workflows if any(t.name == labware_name for t in _labware_templates_of(wf))), None)
    return "the lab's registered labware" if declaring is None else f"workflow '{declaring}'"


def refuse_a_labware_name_of_another_kind(system: ISystem, workflow: WorkflowTemplate) -> None:
    """Raise ``LabwareTemplateConflictError`` when the workflow declares a registered labware name as another kind.

    Changes nothing, so a caller that replaces a workflow runs it before removing the old one.
    """
    registered = {template.name: template for template in system.labware_templates}
    others = [wf for wf in system.get_workflow_templates().values() if wf.name != workflow.name]
    for declared in _labware_templates_of(workflow):
        known = registered.get(declared.name)
        if known is None or known is declared or known.kind == declared.kind:
            continue
        raise LabwareTemplateConflictError(
            known, _declarer_of(others, declared.name), declared, f"workflow '{workflow.name}'",
        )


async def add_workflow_template(
    system: ISystem,
    workflow: WorkflowTemplate,
) -> None:
    """Register a workflow, its bundled methods and threads, and its threads' labware templates on a built system.

    Each labware template gets the system's catalog bound, because the build-time labware pass never sees a
    workflow added later. Raises ``KeyError`` on a duplicate name, and ``LabwareTemplateConflictError`` when
    one of its labware names is registered as a different kind of labware. Nothing is registered when it raises
    ``LabwareTemplateConflictError``.
    """
    refuse_a_labware_name_of_another_kind(system, workflow)
    for thread_template in workflow.thread_templates:
        thread_template.resolve_locations(system.resolve_journey_location)
    for thread_template in workflow.bundled_threads:
        thread_template.resolve_locations(system.resolve_journey_location)

    catalog = system.labware_catalog
    seen_template_ids: set[int] = set()
    existing_labware_names = {lt.name for lt in system.labware_templates}
    for labware_template in _labware_templates_of(workflow):
        if id(labware_template) in seen_template_ids:
            continue
        await labware_template.bind_catalog(catalog)
        seen_template_ids.add(id(labware_template))
        if labware_template.name not in existing_labware_names:
            system.add_labware_template(labware_template)
            existing_labware_names.add(labware_template.name)

    system.add_workflow_template(workflow)
    if workflow.variable_definitions:
        # Replay the build-time def registration so a workflow added post-build
        # resolves defaults and validates submitted values like a built one.
        system.variable_store.register_workflow_definitions(
            workflow.name, workflow.variable_definitions,
        )
    for method_template in workflow.bundled_methods:
        # Registry keys by (workflow_name, name): same-object re-add is a
        # no-op, a distinct object under the same name in this workflow
        # raises MethodTemplateNameCollisionError.
        if isinstance(method_template, MethodTemplate):
            system.add_method_template(workflow.name, method_template)
    # Same order as SdkToSystemBuilder at build time: wf.start/wf.thread first,
    # then bundled-only threads. A same-object re-add is a no-op.
    for thread_template in (*workflow.thread_templates, *workflow.bundled_threads):
        system.add_labware_thread_template(workflow.name, thread_template)
