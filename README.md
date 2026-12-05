# kenryu 研流

A prototype node editor for Python functions, in the spirit of Blender's node editor. Write ordinary type-hinted functions; each one becomes a node you wire up in the browser, run with caching, preview and export as a plain script.

```sh
pip install git+https://github.com/ShashankRaoCoding/kenryu
kenryu path/to/your/nodes                   # opens http://127.0.0.1:8650/
```

To try the demo, clone the repo and install with the demo extras (pandas, numpy, scipy, matplotlib):

```sh
git clone https://github.com/ShashankRaoCoding/kenryu && cd kenryu
pip install ".[demo]"
kenryu examples
```

The RNA-seq demo loads on first start: simulate counts → filter → CPM → PCA and differential expression → plots.

## Your own nodes

Point kenryu at any folder of `.py` files. Every public function becomes a node, and its type hints decide the shape:

```python
def normalise_cpm(counts: pd.DataFrame, log: bool = True) -> pd.DataFrame:
    """Counts per million, optionally log2(CPM + 1)."""
```

| In the signature | On the node |
| --- | --- |
| `int`, `float`, `bool`, `str` parameter | a setting (number box, toggle, text) |
| `Literal["a", "b"]` | a drop-down |
| any other type (`DataFrame`, `Figure`, `AnnData`…) | an input socket of that type; only matching outputs connect |
| no annotation | a socket that accepts anything |
| return type | the output; `tuple[A, B]` gives two |
| first paragraph of the docstring | the description |

No kenryu import is needed. `from kenryu import node` gives an optional decorator for a title, output names, or turning a `str`/`int` parameter into a socket: `@node(title="PCA", outputs=["pcs"], sockets=["path"])`.

## How it behaves

- **Live**: change a setting or a connection and the graph re-runs. Each node is cached by its code, its settings and its inputs, so only what changed (and what's downstream) runs again. Its code means its whole file plus any other file of the folder that file imports, so editing a helper function re-runs the nodes that use it. Edit a function in your editor and switch back: it re-runs the nodes from that file.
- **Previews**: tables, figures and text show in the side panel; figures also show inside the node. Errors show the traceback from your function, and downstream nodes wait.
- **Save / Open** keep graphs in `FOLDER/graphs/`; the canvas also survives a page reload.
- **Export .py** writes the graph as a plain Python script that runs without kenryu.

## Inside kenkyu

[kenkyu](https://github.com/ShashankRaoCoding/kenkyu) uses an installed kenryu for its **Flows**: install this package (`pip install git+https://github.com/ShashankRaoCoding/kenryu`) where kenkyu runs. kenkyu starts it as `kenryu FOLDER --port 8650 --kenkyu` (no browser, the address printed once ready, and an exit when kenkyu closes its stdin), or uses a kenryu already running on 8650, and serves the canvas at `/kenryu/?flow=ID`. `GET /api/info` tells kenkyu it is talking to a kenryu that speaks its protocol. In that mode the canvas loads and saves the flow in kenkyu's library instead of local storage and `graphs/`, and tells kenkyu which node is selected so its figure can go into a document. Runs return each node's cache `key`, which kenkyu stores with a figure to notice when the code behind it changes, and take a `dpi` for figures. The page uses relative addresses, so it works the same at `/` and under `/kenryu/`.

## Prototype limits

- One process and an in-memory cache: restarting loses cached results.
- Nodes get their inputs by reference: a function that changes its input in place also changes the cached copy. Return new objects.
- New settings or sockets on a function need a page reload (a banner offers it); changed function bodies don't.
- The cache knows about the files in your nodes folder, not installed packages: after upgrading a library your nodes use, restart kenryu to clear it.
- The server only answers to `localhost` or an IP address, and refuses requests that change things when the browser says they came from another site, so other web pages can't run your nodes.
- No per-sample "for each" yet, no environments per node, no concurrency.

`static/vendor/` holds [LiteGraph.js](https://github.com/jagenjo/litegraph.js) 0.7.18 (MIT).
