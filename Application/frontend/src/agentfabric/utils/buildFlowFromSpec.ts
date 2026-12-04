import { cloneDeep } from "lodash";
import { NODE_WIDTH } from "@/constants/constants";
import type { AllNodeType, EdgeType } from "@/types/agent";
import type { APIClassType } from "@/types/api";
import {
  cleanEdges,
  getNodeId,
  isValidConnection,
  scapedJSONStringfy,
} from "@/utils/reactFlowUtils";
import { getNodeRenderType } from "@/utils/utils";

/**
 * Materialise a Composer spec into a real canvas graph.
 *
 * THE MODEL NEVER WRITES THIS SHAPE, AND THAT IS THE POINT. The backend hands
 * over only names -- component types, output names, input names -- and this
 * function builds the actual nodes and edges out of the platform's OWN
 * component registry, using the same construction the canvas performs when a
 * person drags a component from the palette and joins two ports by hand:
 *
 *   node.data.node  <- the registry definition, deep-cloned (never synthesised)
 *   node.id         <- getNodeId(type), the canvas's own id scheme
 *   handles         <- scapedJSONStringfy of the exact objects the Handle
 *                      components render, so an edge lands on a port that
 *                      really exists
 *
 * Then every candidate edge is put through `isValidConnection` -- the same
 * type-compatibility and cycle check the canvas runs on a hand-drawn
 * connection -- and `cleanEdges` runs over the result as a final sweep.
 *
 * The consequence is that a confused model can only ever produce a SMALLER
 * graph, never a malformed one. Anything that cannot be built is reported in
 * `dropped` for the caller to show, rather than written to the canvas and
 * discovered later.
 */

export interface FlowSpecNode {
  ref: string;
  type: string;
  config?: Record<string, unknown>;
}

export interface FlowSpecEdge {
  from_ref: string;
  from_output: string;
  to_ref: string;
  to_input: string;
}

export interface BuiltFlow {
  nodes: AllNodeType[];
  edges: EdgeType[];
  /** Human-readable reasons for anything the spec asked for and did not get. */
  dropped: string[];
}

/** Horizontal gap between layout columns; NODE_WIDTH plus breathing room. */
const COLUMN_GAP = NODE_WIDTH + 120;
const ROW_GAP = 340;

/**
 * Longest-path layering, so data reads left-to-right.
 *
 * Depth is "longest distance from a source node", which puts a node to the
 * right of everything feeding it. Cycles cannot survive `isValidConnection`,
 * but the visited set keeps this terminating even if one ever did.
 */
function layerNodes(
  refs: string[],
  edges: FlowSpecEdge[],
): Map<string, number> {
  const incoming = new Map<string, string[]>();
  for (const ref of refs) incoming.set(ref, []);
  for (const e of edges) {
    if (incoming.has(e.to_ref)) incoming.get(e.to_ref)!.push(e.from_ref);
  }

  const depth = new Map<string, number>();
  const resolve = (ref: string, seen: Set<string>): number => {
    if (depth.has(ref)) return depth.get(ref)!;
    if (seen.has(ref)) return 0;
    seen.add(ref);
    const parents = incoming.get(ref) ?? [];
    const d = parents.length
      ? Math.max(...parents.map((p) => resolve(p, seen) + 1))
      : 0;
    depth.set(ref, d);
    return d;
  };
  for (const ref of refs) resolve(ref, new Set());
  return depth;
}

/**
 * The connectable input fields of a component, as the canvas defines them.
 *
 * A template entry is a port only when it declares `input_types`; plain value
 * fields (a temperature box, a checkbox) have none and can never be an edge
 * target, so offering them would produce an edge with nowhere to land.
 */
export function connectableInputs(component: APIClassType): string[] {
  const template = (component?.template ?? {}) as Record<string, any>;
  return Object.keys(template).filter((key) => {
    const field = template[key];
    return (
      field &&
      typeof field === "object" &&
      Array.isArray(field.input_types) &&
      field.input_types.length > 0
    );
  });
}

/** The output names a component exposes. */
export function componentOutputs(component: APIClassType): string[] {
  return (component?.outputs ?? [])
    .map((o: any) => o?.name)
    .filter((n: any): n is string => typeof n === "string" && n.length > 0);
}

export function buildFlowFromSpec(
  specNodes: FlowSpecNode[],
  specEdges: FlowSpecEdge[],
  templates: Record<string, APIClassType>,
): BuiltFlow {
  const dropped: string[] = [];
  const nodes: AllNodeType[] = [];
  /** spec ref -> the real canvas node id we minted for it. */
  const idByRef = new Map<string, string>();
  const componentByRef = new Map<string, APIClassType>();
  /** spec ref -> component type, for the edge's `dataType`. */
  const typeByRef = new Map<string, string>();

  const placeable = specNodes.filter((n) => {
    const component = templates?.[n.type];
    if (!component) {
      // Reachable even though the backend checked the catalogue: the client
      // sends the catalogue from this same store, so a miss here means the
      // types store changed underneath the request. Drop, do not guess.
      dropped.push(`Component "${n.type}" is not available in this builder.`);
      return false;
    }
    return true;
  });

  const depth = layerNodes(
    placeable.map((n) => n.ref),
    specEdges,
  );
  const rowCursor = new Map<number, number>();

  for (const spec of placeable) {
    const component = cloneDeep(templates[spec.type]) as APIClassType;
    const id = getNodeId(spec.type);

    // Literal field values. Only writes over a field that already exists and
    // already carries a `value`, so an unexpected key cannot bend the node's
    // shape -- at worst the setting is ignored and the node keeps its default.
    const template = (component.template ?? {}) as Record<string, any>;
    for (const [key, value] of Object.entries(spec.config ?? {})) {
      const field = template[key];
      if (field && typeof field === "object" && "value" in field) {
        field.value = value;
      } else {
        dropped.push(
          `Ignored setting "${key}" on ${component.display_name || spec.type}.`,
        );
      }
    }

    const d = depth.get(spec.ref) ?? 0;
    const row = rowCursor.get(d) ?? 0;
    rowCursor.set(d, row + 1);

    nodes.push({
      id,
      type: getNodeRenderType("genericnode"),
      position: { x: d * COLUMN_GAP, y: row * ROW_GAP },
      data: {
        id,
        type: spec.type,
        node: component,
        showNode: !component.minimized,
      },
    } as AllNodeType);

    idByRef.set(spec.ref, id);
    componentByRef.set(spec.ref, component);
    typeByRef.set(spec.ref, spec.type);
  }

  const edges: EdgeType[] = [];
  for (const spec of specEdges) {
    const sourceId = idByRef.get(spec.from_ref);
    const targetId = idByRef.get(spec.to_ref);
    if (!sourceId || !targetId) continue; // its node was dropped above

    const sourceComponent = componentByRef.get(spec.from_ref)!;
    const targetComponent = componentByRef.get(spec.to_ref)!;

    const output = (sourceComponent.outputs ?? []).find(
      (o: any) => o?.name === spec.from_output,
    );
    const targetField = (targetComponent.template ?? {})[spec.to_input];
    // The field must exist AND be a port. A plain value field (a temperature
    // box) has no `input_types`, renders no Handle, and an edge aimed at it
    // would point at nothing. The catalogue only advertises connectable
    // inputs, so this is belt-and-braces -- but the invariant belongs here,
    // where the edge is built, rather than resting on the catalogue being right.
    const targetIsPort =
      !!targetField &&
      typeof targetField === "object" &&
      Array.isArray((targetField as any).input_types) &&
      (targetField as any).input_types.length > 0;
    if (!output || !targetIsPort) {
      dropped.push(
        `Could not connect ${sourceComponent.display_name || spec.from_ref} to ${
          targetComponent.display_name || spec.to_ref
        } — no such port.`,
      );
      continue;
    }

    // Exactly the objects NodeOutputParameter and RenderInputParameters render
    // as Handle ids. Any divergence here yields an edge pointing at a port that
    // does not exist, which is the failure this whole module exists to prevent.
    //
    // `dataType` is the COMPONENT TYPE, never its display label:
    // isValidConnection matches it against the target's `input_types`.
    const sourceHandleObject = {
      output_types: [(output as any).selected ?? (output as any).types?.[0]],
      id: sourceId,
      dataType: typeByRef.get(spec.from_ref) ?? "",
      name: (output as any).name,
    };

    const targetHandleObject: Record<string, unknown> = {
      inputTypes: (targetField as any).input_types,
      type: (targetField as any).type,
      id: targetId,
      fieldName: spec.to_input,
    };
    if ((targetField as any).proxy) {
      targetHandleObject.proxy = (targetField as any).proxy;
    }

    const sourceHandle = scapedJSONStringfy(sourceHandleObject);
    const targetHandle = scapedJSONStringfy(targetHandleObject);

    // The canvas's own verdict on this connection: type compatibility, and no
    // cycles. Checked against the edges accepted SO FAR, exactly as the canvas
    // would when drawing them one at a time.
    const valid = isValidConnection(
      { source: sourceId, target: targetId, sourceHandle, targetHandle },
      nodes,
      edges,
    );
    if (!valid) {
      dropped.push(
        `Skipped an incompatible connection: ${
          sourceComponent.display_name || spec.from_ref
        } → ${targetComponent.display_name || spec.to_ref}.`,
      );
      continue;
    }

    edges.push({
      id: `reactFlow__edge-${sourceId}${sourceHandle}-${targetId}${targetHandle}`,
      source: sourceId,
      target: targetId,
      sourceHandle,
      targetHandle,
      data: {
        sourceHandle: sourceHandleObject,
        targetHandle: targetHandleObject,
      },
      animated: false,
      className: "",
      selected: false,
    } as unknown as EdgeType);
  }

  // Final sweep with the platform's own reconciler, so anything that would be
  // stripped when the agent is opened is stripped now, while we can report it.
  const swept = cleanEdges(nodes, edges);
  if (swept.length !== edges.length) {
    dropped.push(
      `${edges.length - swept.length} connection(s) were removed as unusable.`,
    );
  }

  return { nodes, edges: swept, dropped };
}
