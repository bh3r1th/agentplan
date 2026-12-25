"""Generate independent and combined transformations for later validation."""

from agentplan_aepm.ir import (
    Artifact,
    Dependency,
    ModelNode,
    Plan,
    ProviderName,
    ToolNode,
    canonical,
)
from agentplan_aepm.validation import policy_violations


class ModelAlternative(Artifact):
    provider: ProviderName
    model: str
    version: str

    @property
    def model_id(self) -> str:
        return f"{self.provider}/{self.model}"


def optimize(
    plan: Plan,
    first_version: int,
    parallelism: int = 4,
    alternatives: tuple[ModelAlternative, ...] = (),
) -> tuple[Plan, ...]:
    if not plan.executable:
        raise ValueError("compile a verified task before optimizing")
    if first_version <= plan.version or parallelism < 1:
        raise ValueError("candidate versions must increase and parallelism must be positive")
    transforms = ("parallelize", "deduplicate", "reduce-context", "enable-cache")
    variants: list[tuple[str, ...]] = [(step,) for step in transforms]
    variants.append(transforms)
    candidates: list[Plan] = []
    signatures: set[str] = set()
    specs = {tool.name: tool for tool in plan.tools}
    safe_parallel = {
        node.id for node in plan.nodes if not isinstance(node, ToolNode) or specs[node.tool].pure
    }
    required_order_nodes = {
        endpoint
        for node in plan.nodes
        for edge in node.after
        if not edge.relaxable
        for endpoint in (edge.node, node.id)
    }
    original_nodes = plan.model_dump(mode="json")["nodes"]

    def candidate(steps: tuple[str, ...], alternative: ModelAlternative | None = None) -> None:
        data = plan.model_dump(mode="json")
        applied = set()
        if "parallelize" in steps:
            data["parallelism"] = min(plan.limits.max_parallel, max(plan.parallelism, parallelism))
            if data["parallelism"] != plan.parallelism:
                applied.add("parallelize")
        if alternative is not None:
            dep = Dependency(kind="model", name=alternative.model_id, version=alternative.version)
            existing = {item.key: item.version for item in plan.dependencies}
            if dep.key not in existing:
                data["dependencies"].append(dep.model_dump())
            elif existing[dep.key] != dep.version:
                raise ValueError(f"conflicting versions for {dep.key}")
        nodes = []
        aliases = {}
        seen: dict[str, str] = {}
        for original in plan.nodes:
            node = original.model_dump(mode="json")
            if "parallelize" in steps and original.id in safe_parallel:
                node["after"] = [
                    edge
                    for edge in node["after"]
                    if not edge["relaxable"] or edge["node"] not in safe_parallel
                ]
                if len(node["after"]) != len(original.after):
                    applied.add("parallelize")
            if "reduce-context" in steps:
                previous_context = node["context"]
                node["context"] = [
                    {"name": name, "optional": False}
                    for name in dict.fromkeys(
                        ref.name for ref in original.context if not ref.optional
                    )
                ]
                if node["context"] != previous_context:
                    applied.add("reduce-context")
            if isinstance(original, ToolNode):
                reusable = specs[original.tool].reusable
            else:
                reusable = original.inference.reusable
                if alternative is not None and original.inference.model_id != alternative.model_id:
                    applied.add(f"select-model:{alternative.model_id}")
                    node["inference"].update(
                        provider=alternative.provider, model=alternative.model, reusable=False
                    )
                    node["cache"] = False
                    reusable = False
            if "enable-cache" in steps and reusable and not node["cache"]:
                node["cache"] = True
                applied.add("enable-cache")
            if (
                "deduplicate" in steps
                and isinstance(original, ToolNode)
                and reusable
                and original.id not in required_order_nodes
            ):
                # Keep only equivalent declarations. A descendant cannot have identical bindings
                # and ordering constraints to its ancestor in an acyclic plan.
                key = canonical({k: v for k, v in node.items() if k != "id"})
                if key in seen:
                    aliases[node["id"]] = seen[key]
                    applied.add("deduplicate")
                    continue
                seen[key] = node["id"]
            nodes.append(node)
        for node in nodes:
            for edge in node["after"]:
                edge["node"] = aliases.get(edge["node"], edge["node"])
            for binding in node["bindings"].values():
                if binding["source"] == "node":
                    binding["ref"] = aliases.get(binding["ref"], binding["ref"])
        data["nodes"] = nodes
        data["output"] = aliases.get(plan.output, plan.output)
        if data["nodes"] == original_nodes and data["parallelism"] == plan.parallelism:
            return
        signature = canonical(
            [data["nodes"], data["parallelism"], data["output"], data["dependencies"]]
        )
        if signature in signatures:
            return
        signatures.add(signature)
        data["version"] = first_version + len(candidates)
        data["derived_from"] = plan.ref.model_dump()
        data["changes"] = (
            *(step for step in steps if step in applied),
            *(step for step in sorted(applied) if step.startswith("select-model:")),
        )
        proposed = Plan.model_validate(data)
        if not policy_violations(plan, proposed):
            candidates.append(proposed)

    for steps in variants:
        candidate(steps)
    active_models = {node.inference.model_id for node in plan.nodes if isinstance(node, ModelNode)}
    for alternative in alternatives:
        if alternative.model_id not in plan.limits.permitted_models:
            raise ValueError(
                f"alternative {alternative.model_id} must be permitted in the source plan"
            )
        if active_models and active_models != {alternative.model_id}:
            candidate((), alternative)
            candidate(transforms, alternative)
    return tuple(candidates)
