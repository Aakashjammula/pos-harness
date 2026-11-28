"use client";

import { useMemo } from "react";
import { Background, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { ToolInfo } from "@/lib/tools";

const NODE_BASE = "rounded-lg border px-3 py-1.5 text-[12px] font-medium whitespace-nowrap";
const BARE = { background: "transparent", border: "none", padding: 0, width: "auto" } as const;

/** Where a tool comes from, as a group name: "files & shell", "skills", or a connector. */
export function groupOf(tool: ToolInfo): string {
  if (tool.source.startsWith("mcp:")) return tool.source.slice(4);
  if (tool.source === "filesystem") return "files & shell";
  return tool.source;
}

/** The short name inside its group: "mcp__tavily__tavily_search" -> "tavily_search". */
export function shortName(tool: ToolInfo): string {
  return tool.source.startsWith("mcp:") ? tool.name.replace(`mcp__${tool.source.slice(4)}__`, "") : tool.name;
}

function box(id: string, x: number, y: number, label: React.ReactNode, type: "input" | "output" | "default"): Node {
  return { id, position: { x, y }, data: { label }, type, draggable: false, style: BARE };
}

/** Level 1: the model and one node per group. Level 2: a group and its tools. */
function toGraph(tools: ToolInfo[], model: string, group: string | null): { nodes: Node[]; edges: Edge[] } {
  const edges: Edge[] = [];
  if (group === null) {
    const groups = [...new Map(tools.map((t) => [groupOf(t), 0])).keys()];
    const nodes = [box("root", 0, Math.max(0, (groups.length - 1) * 24), <div className={`${NODE_BASE} border-accent-tint bg-accent-tint text-accent`}>{model}</div>, "input")];
    groups.forEach((g, i) => {
      const n = tools.filter((t) => groupOf(t) === g).length;
      nodes.push(
        box(`g:${g}`, 260, i * 48, (
          <div className={`${NODE_BASE} cursor-pointer border-border bg-surface-sunken text-text hover:border-accent`}>
            {g} <span className="text-text-faint">· {n} ›</span>
          </div>
        ), "output")
      );
      edges.push({ id: `root-${g}`, source: "root", target: `g:${g}`, animated: true, style: { stroke: "var(--border)" } });
    });
    return { nodes, edges };
  }
  const mine = tools.filter((t) => groupOf(t) === group);
  const nodes = [box("root", 0, Math.max(0, (mine.length - 1) * 21), <div className={`${NODE_BASE} border-accent-tint bg-accent-tint text-accent`}>{group}</div>, "input")];
  mine.forEach((t, i) => {
    nodes.push(
      box(t.name, 260, i * 42, (
        <div title={t.description} className={`${NODE_BASE} border-border bg-surface-sunken ${t.active ? "text-text" : "text-text-faint opacity-60"}`}>
          {shortName(t)}
        </div>
      ), "output")
    );
    edges.push({ id: `root-${t.name}`, source: "root", target: t.name, style: { stroke: "var(--border)" } });
  });
  return { nodes, edges };
}

/** What the agent can call, as a graph: groups first, a click opens one. */
export function ToolGraph({
  tools,
  model,
  group,
  onOpenGroup,
}: {
  tools: ToolInfo[];
  model: string;
  group: string | null;
  onOpenGroup: (group: string) => void;
}) {
  const graph = useMemo(() => toGraph(tools, model, group), [tools, model, group]);
  return (
    <div className="h-[420px] w-full overflow-hidden rounded-xl border border-border">
      <ReactFlow
        key={group ?? "root"}
        nodes={graph.nodes}
        edges={graph.edges}
        fitView
        fitViewOptions={{ padding: 0.2 }}
        nodesConnectable={false}
        nodesDraggable={false}
        zoomOnScroll={false}
        panOnDrag={false}
        onNodeClick={(_, node) => node.id.startsWith("g:") && onOpenGroup(node.id.slice(2))}
      >
        <Background gap={16} color="var(--border)" />
      </ReactFlow>
    </div>
  );
}
