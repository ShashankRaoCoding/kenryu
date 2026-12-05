"""Turn plain Python functions into node types.

Every public function defined in a .py file of the nodes folder becomes a
node. Its type hints decide the node's shape:

* parameters typed str, int, float, bool or Literal[...] become settings
  (widgets on the node);
* every other parameter becomes an input socket, typed by its annotation
  (DataFrame, Figure, AnnData, ...); unannotated ones accept anything;
* the return annotation gives the output socket(s); tuple[A, B] gives two.

@node is optional. Use it to rename outputs, give a title, or force a
str/int parameter to be a socket instead of a setting.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import sys
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, get_args, get_origin

WIDGET_TYPES = {str: "str", int: "int", float: "float", bool: "bool", Path: "str"}


def node(fn: Callable | None = None, *, title: str | None = None, outputs: list[str] | None = None,
         sockets: list[str] | None = None, category: str | None = None):
    """Optional decorator: extra details for a node."""

    def wrap(f: Callable) -> Callable:
        f.__kenryu__ = {"title": title, "outputs": outputs, "sockets": set(sockets or []), "category": category}
        return f

    return wrap(fn) if fn is not None else wrap


@dataclass
class Socket:
    name: str
    type: str  # a type name such as "DataFrame"; "*" accepts anything


@dataclass
class Param:
    name: str
    type: str  # str, int, float, bool or choice
    default: Any = None
    choices: list[Any] | None = None


@dataclass
class NodeType:
    id: str  # "module.function"
    title: str
    category: str
    doc: str
    fn: Callable = field(repr=False)
    source_hash: str
    inputs: list[Socket]
    params: list[Param]
    outputs: list[Socket]
    required: set[str] = field(default_factory=set)  # inputs without a default

    def spec(self) -> dict:
        return {
            "id": self.id, "title": self.title, "category": self.category, "doc": self.doc,
            "inputs": [s.__dict__ for s in self.inputs],
            "params": [p.__dict__ for p in self.params],
            "outputs": [s.__dict__ for s in self.outputs],
            "required": sorted(self.required),
        }


def type_name(t: Any) -> str:
    if t is inspect.Parameter.empty or t is Any or t is None:
        return "*"
    if isinstance(t, str):  # unresolved forward reference
        return t.split(".")[-1]
    origin = get_origin(t)
    if origin is not None:  # list[str], Optional[X] ...
        return getattr(origin, "__name__", str(origin))
    return getattr(t, "__name__", str(t))


def _hints(fn: Callable) -> dict[str, Any]:
    try:
        return typing.get_type_hints(fn)
    except Exception:  # a type that cannot be resolved: fall back to raw annotations
        return dict(getattr(fn, "__annotations__", {}))


def describe(fn: Callable, module: str) -> NodeType:
    extra = getattr(fn, "__kenryu__", {})
    hints = _hints(fn)
    sig = inspect.signature(fn)
    inputs, params, required = [], [], set()
    for p in sig.parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        ann = hints.get(p.name, p.annotation)
        default = None if p.default is inspect.Parameter.empty else p.default
        if get_origin(ann) is Literal and p.name not in extra.get("sockets", ()):
            choices = list(get_args(ann))
            params.append(Param(p.name, "choice", default if default is not None else choices[0], choices))
        elif ann in WIDGET_TYPES and p.name not in extra.get("sockets", ()):
            wt = WIDGET_TYPES[ann]
            if default is None:
                default = {"str": "", "int": 0, "float": 0.0, "bool": False}[wt]
            params.append(Param(p.name, wt, str(default) if ann is Path else default))
        else:
            inputs.append(Socket(p.name, type_name(ann)))
            if p.default is inspect.Parameter.empty:
                required.add(p.name)

    ret = hints.get("return", sig.return_annotation)
    names = extra.get("outputs")
    if get_origin(ret) is tuple and get_args(ret) and Ellipsis not in get_args(ret):
        types = [type_name(a) for a in get_args(ret)]
    elif ret is None or ret is type(None):
        types = []
    else:
        types = [type_name(ret)]
    if names and len(names) != len(types):
        raise ValueError(f"{fn.__name__}: @node outputs names {len(names)} outputs, the return type has {len(types)}")
    outputs = [Socket((names or [])[i] if names else (t.lower() if t != "*" else "out"), t) for i, t in enumerate(types)]

    try:
        src = inspect.getsource(fn)
    except OSError:
        src = fn.__qualname__
    doc = (inspect.getdoc(fn) or "").strip().split("\n\n")[0].replace("\n", " ")
    return NodeType(
        id=f"{module}.{fn.__name__}",
        title=extra.get("title") or fn.__name__.replace("_", " ").capitalize(),
        category=extra.get("category") or module,
        doc=doc, fn=fn, source_hash=hashlib.sha1(src.encode()).hexdigest()[:12],
        inputs=inputs, params=params, outputs=outputs, required=required,
    )


def _folder_imports(mod: Any, names: set[str]) -> set[str]:
    """The other files of the nodes folder that a module uses, by name.

    Catches `import other` and `from other import helper` (functions and
    classes remember the module they were defined in).
    """
    used = set()
    for value in vars(mod).values():
        if inspect.ismodule(value):
            m = value.__name__
        else:
            m = getattr(value, "__module__", None) if (inspect.isfunction(value) or inspect.isclass(value)) else None
        if m in names and m != mod.__name__:
            used.add(m)
    return used


def _closure(name: str, deps: dict[str, set[str]]) -> set[str]:
    """A module and every folder module it depends on, directly or not."""
    seen, stack = set(), [name]
    while stack:
        m = stack.pop()
        if m not in seen:
            seen.add(m)
            stack.extend(deps.get(m, ()))
    return seen


class Registry:
    """The node types found in a folder of .py files, reloaded when a file changes."""

    def __init__(self, folder: str | Path):
        self.folder = Path(folder).resolve()
        self.types: dict[str, NodeType] = {}
        self.errors: dict[str, str] = {}  # file -> import error
        self._mtimes: dict[Path, float] = {}

    def files(self) -> list[Path]:
        return sorted(p for p in self.folder.glob("*.py") if not p.name.startswith("_"))

    def refresh(self) -> bool:
        """Reload if any file changed. Returns True when something was reloaded."""
        mtimes = {p: p.stat().st_mtime for p in self.files()}
        if mtimes == self._mtimes:
            return False
        self._mtimes = mtimes
        self.types, self.errors = {}, {}
        if str(self.folder) not in sys.path:
            sys.path.insert(0, str(self.folder))
        names = {p.stem for p in mtimes}
        # Forget the old copies first, so a file that imports another file of
        # the folder gets the new one, not what was loaded before the edit.
        for name in names:
            sys.modules.pop(name, None)

        file_hash: dict[str, str] = {}
        deps: dict[str, set[str]] = {}
        loaded: list[tuple[Path, Any]] = []
        for path in mtimes:
            name = path.stem
            file_hash[name] = hashlib.sha1(path.read_bytes()).hexdigest()
            try:
                spec = importlib.util.spec_from_file_location(name, path)
                mod = importlib.util.module_from_spec(spec)
                sys.modules[name] = mod
                spec.loader.exec_module(mod)
            except Exception as e:  # show the error instead of failing the whole palette
                self.errors[path.name] = f"{type(e).__name__}: {e}"
                continue
            deps[name] = _folder_imports(mod, names)
            loaded.append((path, mod))

        for path, mod in loaded:
            name = path.stem
            # A node's result depends on more than its own source: helpers in
            # the same file, and other files of the folder it imports. So the
            # cache key covers the whole file and those files. Editing one
            # function re-runs every node from that file, which costs a little
            # time but never shows a result from old code.
            code = "".join(file_hash[m] for m in sorted(_closure(name, deps)))
            for fname, fn in vars(mod).items():
                if fname.startswith("_") or not inspect.isfunction(fn) or fn.__module__ != name:
                    continue
                try:
                    nt = describe(fn, name)
                except Exception as e:
                    self.errors[f"{path.name}:{fname}"] = str(e)
                    continue
                nt.source_hash = hashlib.sha1((nt.source_hash + code).encode()).hexdigest()[:12]
                self.types[nt.id] = nt
        return True

    def specs(self) -> dict:
        self.refresh()
        return {"types": [t.spec() for t in self.types.values()], "errors": self.errors}
