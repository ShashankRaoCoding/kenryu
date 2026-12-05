"""Running a graph of nodes, with a cache so only what changed runs again.

A graph is plain JSON:

    {"nodes": [{"id": "1", "type": "rnaseq.simulate_counts", "params": {"n_genes": 2000}}, ...],
     "links": [{"from": "1", "out": 0, "to": "2", "input": "counts"}, ...]}

Each node's cache key comes from its function's source, its settings and
the keys of everything upstream. Change a setting (or edit the function)
and that node and everything downstream run again; the rest is reused.
"""

from __future__ import annotations

import hashlib
import json
import time
import traceback
from collections import OrderedDict
from typing import Any

from .preview import preview, summary
from .registry import Registry


class GraphError(ValueError):
    pass


def topo_order(graph: dict) -> list[str]:
    ids = [str(n["id"]) for n in graph.get("nodes", [])]
    deps: dict[str, set[str]] = {i: set() for i in ids}
    for link in graph.get("links", []):
        src, dst = str(link["from"]), str(link["to"])
        if src in deps and dst in deps:
            deps[dst].add(src)
    order, done, visiting = [], set(), set()

    def visit(i: str) -> None:
        if i in done:
            return
        if i in visiting:
            raise GraphError("the graph has a cycle")
        visiting.add(i)
        for d in sorted(deps[i]):
            visit(d)
        visiting.discard(i)
        done.add(i)
        order.append(i)

    for i in ids:
        visit(i)
    return order


def upstream(graph: dict, target: str) -> set[str]:
    back: dict[str, set[str]] = {}
    for link in graph.get("links", []):
        back.setdefault(str(link["to"]), set()).add(str(link["from"]))
    seen, stack = set(), [target]
    while stack:
        i = stack.pop()
        if i not in seen:
            seen.add(i)
            stack.extend(back.get(i, ()))
    return seen


class Engine:
    def __init__(self, registry: Registry, cache_size: int = 256):
        self.registry = registry
        self.cache: OrderedDict[str, tuple] = OrderedDict()  # key -> outputs
        self.cache_size = cache_size

    def _remember(self, key: str, outputs: tuple) -> None:
        self.cache[key] = outputs
        self.cache.move_to_end(key)
        while len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)

    def run(self, graph: dict, target: str | None = None, dpi: int = 110) -> dict[str, dict]:
        """Run the graph (or just what target needs). Returns a result per node.

        Each finished node's result carries its cache key: the same key means
        the same function source, settings and inputs, so the same output.
        kenkyu uses it to tell whether a figure in a document is out of date.
        """
        self.registry.refresh()
        nodes = {str(n["id"]): n for n in graph.get("nodes", [])}
        order = topo_order(graph)
        if target is not None:
            needed = upstream(graph, str(target))
            order = [i for i in order if i in needed]
        incoming: dict[str, dict[str, tuple[str, int]]] = {}
        for link in graph.get("links", []):
            incoming.setdefault(str(link["to"]), {})[link["input"]] = (str(link["from"]), int(link.get("out", 0)))

        keys: dict[str, str] = {}
        values: dict[str, tuple] = {}
        results: dict[str, dict] = {}
        for nid in order:
            n = nodes[nid]
            nt = self.registry.types.get(n["type"])
            if nt is None:
                results[nid] = {"status": "error", "error": f"no node type {n['type']!r} (was the function renamed or removed?)"}
                continue
            params = {p.name: n.get("params", {}).get(p.name, p.default) for p in nt.params}
            # Settings arrive from the browser as JSON; give them their declared types.
            for p in nt.params:
                try:
                    if p.type == "int":
                        params[p.name] = int(params[p.name])
                    elif p.type == "float":
                        params[p.name] = float(params[p.name])
                    elif p.type == "bool":
                        params[p.name] = params[p.name] in (True, "true", "True", 1, "1")
                except (TypeError, ValueError):
                    pass

            args: dict[str, Any] = {}
            arg_keys: dict[str, str] = {}
            blocked = None
            for s in nt.inputs:
                src = incoming.get(nid, {}).get(s.name)
                if src is None:
                    if s.name in nt.required:
                        blocked = f"connect its {s.name!r} input"
                    continue
                src_id, out = src
                if src_id not in values:
                    blocked = "an upstream node did not finish"
                    continue
                if out >= len(values[src_id]):
                    blocked = f"input {s.name!r} is linked to an output that no longer exists"
                    continue
                args[s.name] = values[src_id][out]
                arg_keys[s.name] = f"{keys[src_id]}:{out}"
            if blocked:
                results[nid] = {"status": "waiting", "error": blocked.capitalize() + "."}
                continue

            key = hashlib.sha1(json.dumps(
                [nt.id, nt.source_hash, params, arg_keys], sort_keys=True, default=str).encode()).hexdigest()
            keys[nid] = key
            cached = key in self.cache
            started = time.perf_counter()
            if cached:
                outputs = self.cache[key]
                self.cache.move_to_end(key)
            else:
                try:
                    ret = nt.fn(**args, **params)
                except Exception as e:
                    # Start the traceback at the user's function, not at this loop.
                    tb = "".join(traceback.format_exception(type(e), e, e.__traceback__.tb_next))
                    results[nid] = {"status": "error", "error": f"{type(e).__name__}: {e}", "traceback": tb}
                    continue
                if len(nt.outputs) > 1:
                    outputs = tuple(ret)
                elif len(nt.outputs) == 1:
                    outputs = (ret,)
                else:
                    outputs = ()
                self._remember(key, outputs)
            values[nid] = outputs
            res: dict[str, Any] = {"status": "ok", "cached": cached, "key": key,
                                   "seconds": round(time.perf_counter() - started, 3)}
            if outputs:
                res["summary"] = " · ".join(summary(o) for o in outputs)
                try:
                    res["preview"] = preview(outputs[0], dpi)
                except Exception as e:  # a preview failing should not fail the node
                    res["preview"] = {"kind": "text", "text": f"(no preview: {e})"}
            results[nid] = res
        return results


def export_script(graph: dict, registry: Registry) -> str:
    """The graph as a plain Python script that runs without nagare."""
    registry.refresh()
    nodes = {str(n["id"]): n for n in graph.get("nodes", [])}
    order = topo_order(graph)
    incoming: dict[str, dict[str, tuple[str, int]]] = {}
    for link in graph.get("links", []):
        incoming.setdefault(str(link["to"]), {})[link["input"]] = (str(link["from"]), int(link.get("out", 0)))

    imports: dict[str, list[str]] = {}
    lines: list[str] = []
    outnames: dict[str, list[str]] = {}
    for nid in order:
        n = nodes[nid]
        nt = registry.types.get(n["type"])
        if nt is None:
            lines.append(f"# node {nid}: unknown type {n['type']}")
            continue
        module, fname = nt.id.rsplit(".", 1)
        imports.setdefault(module, [])
        if fname not in imports[module]:
            imports[module].append(fname)
        var = f"{fname}_{nid}"
        names = [var] if len(nt.outputs) <= 1 else [f"{var}_{o.name}" for o in nt.outputs]
        outnames[nid] = names
        args = []
        for s in nt.inputs:
            src = incoming.get(nid, {}).get(s.name)
            if src and src[0] in outnames and src[1] < len(outnames[src[0]]):
                args.append(f"{s.name}={outnames[src[0]][src[1]]}")
        for p in nt.params:
            v = n.get("params", {}).get(p.name, p.default)
            if v != p.default:
                args.append(f"{p.name}={v!r}")
        call = f"{fname}({', '.join(args)})"
        lhs = ", ".join(names) + " = " if nt.outputs else ""
        lines.append(f"{lhs}{call}")

    head = ["# Generated by nagare. Runs on its own: python this_file.py",
            "import sys",
            f"sys.path.insert(0, {str(registry.folder)!r})  # the folder holding your node functions",
            ""]
    head += [f"from {m} import {', '.join(fs)}" for m, fs in imports.items()]
    return "\n".join(head + [""] + lines) + "\n"
