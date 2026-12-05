import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

from nagare.engine import Engine, GraphError, export_script, topo_order
from nagare.registry import Registry

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def demo_graph(**params):
    return {
        "nodes": [
            {"id": "1", "type": "rnaseq.simulate_counts", "params": {"n_genes": 300, **params}},
            {"id": "2", "type": "rnaseq.filter_low_counts", "params": {}},
            {"id": "3", "type": "rnaseq.normalise_cpm", "params": {"log": True}},
            {"id": "4", "type": "rnaseq.differential_expression", "params": {}},
            {"id": "5", "type": "rnaseq.volcano_plot", "params": {}},
            {"id": "6", "type": "rnaseq.split_groups", "params": {}},
        ],
        "links": [
            {"from": "1", "out": 0, "to": "2", "input": "counts"},
            {"from": "2", "out": 0, "to": "3", "input": "counts"},
            {"from": "3", "out": 0, "to": "4", "input": "data"},
            {"from": "4", "out": 0, "to": "5", "input": "de"},
            {"from": "3", "out": 0, "to": "6", "input": "data"},
        ],
    }


def test_registry_reads_type_hints():
    reg = Registry(EXAMPLES)
    reg.refresh()
    assert not reg.errors
    pca = reg.types["rnaseq.pca"].spec()
    assert pca["inputs"] == [{"name": "data", "type": "DataFrame"}]
    assert {p["name"]: p["type"] for p in pca["params"]} == {"n_components": "int", "scale": "choice"}
    assert pca["params"][1]["choices"] == ["none", "zscore"]
    assert pca["outputs"] == [{"name": "dataframe", "type": "DataFrame"}]
    assert reg.types["rnaseq.volcano_plot"].spec()["outputs"][0]["type"] == "Figure"
    assert [o["type"] for o in reg.types["rnaseq.split_groups"].spec()["outputs"]] == ["DataFrame", "DataFrame"]
    assert reg.types["rnaseq.load_counts"].spec()["inputs"] == []  # str path is a setting


def test_run_caches_and_reruns_only_downstream():
    reg = Registry(EXAMPLES)
    eng = Engine(reg)
    first = eng.run(demo_graph())
    assert all(r["status"] == "ok" for r in first.values()), first
    assert not any(r["cached"] for r in first.values())
    assert first["5"]["preview"]["kind"] == "image"
    assert first["4"]["preview"]["kind"] == "table"
    assert first["6"]["summary"].count("DataFrame") == 2

    again = eng.run(demo_graph())
    assert all(r["cached"] for r in again.values())

    g = demo_graph()
    g["nodes"][2]["params"]["log"] = False  # change normalisation
    third = eng.run(g)
    assert third["1"]["cached"] and third["2"]["cached"]
    assert not third["3"]["cached"] and not third["4"]["cached"] and not third["5"]["cached"]


def test_errors_and_missing_inputs():
    reg = Registry(EXAMPLES)
    eng = Engine(reg)
    g = demo_graph()
    g["nodes"][3]["params"]["group_a"] = "Z"  # no such group: DE raises
    g["nodes"].append({"id": "7", "type": "rnaseq.pca", "params": {}})  # unconnected
    res = eng.run(g)
    assert res["4"]["status"] == "error" and "at least two samples" in res["4"]["error"]
    assert res["5"]["status"] == "waiting"
    assert res["7"]["status"] == "waiting" and "'data'" in res["7"]["error"]
    assert res["3"]["status"] == "ok"


def test_target_runs_only_upstream():
    reg = Registry(EXAMPLES)
    res = Engine(reg).run(demo_graph(), target="3")
    assert set(res) == {"1", "2", "3"}


def test_cycle_is_an_error():
    g = {"nodes": [{"id": "1"}, {"id": "2"}], "links": [{"from": "1", "to": "2", "input": "x"}, {"from": "2", "to": "1", "input": "x"}]}
    try:
        topo_order(g)
    except GraphError:
        return
    raise AssertionError("cycle not detected")


def test_editing_a_function_invalidates_its_cache(tmp_path):
    f = tmp_path / "mine.py"
    f.write_text("def double(x: int = 2) -> int:\n    return x * 2\n\ndef add_one(v) -> int:\n    return v + 1\n")
    reg = Registry(tmp_path)
    eng = Engine(reg)
    g = {"nodes": [{"id": "1", "type": "mine.double", "params": {"x": 5}}, {"id": "2", "type": "mine.add_one", "params": {}}],
         "links": [{"from": "1", "out": 0, "to": "2", "input": "v"}]}
    assert eng.run(g)["2"]["summary"] == "11"
    time.sleep(0.01)
    f.write_text("def double(x: int = 2) -> int:\n    return x * 3\n\ndef add_one(v) -> int:\n    return v + 1\n")
    import os
    os.utime(f, (time.time() + 5, time.time() + 5))
    res = eng.run(g)
    assert res["1"]["cached"] is False and res["2"]["summary"] == "16"


def test_export_runs_on_its_own(tmp_path):
    reg = Registry(EXAMPLES)
    script = export_script(demo_graph(seed=7), reg)
    assert "from rnaseq import" in script and "seed=7" in script
    assert "split_groups_6_dataframe" in script  # two outputs get two names
    path = tmp_path / "pipeline.py"
    path.write_text(script + "\nprint(differential_expression_4.shape)\n")
    out = subprocess.run([sys.executable, str(path)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().startswith("(")


def test_bad_module_is_reported_not_fatal(tmp_path):
    (tmp_path / "ok.py").write_text("def f(x: int = 1) -> int:\n    return x\n")
    (tmp_path / "broken.py").write_text("import not_a_real_module\n")
    reg = Registry(tmp_path)
    specs = reg.specs()
    assert [t["id"] for t in specs["types"]] == ["ok.f"]
    assert "broken.py" in specs["errors"]


def test_results_carry_cache_keys_and_dpi():
    reg = Registry(EXAMPLES)
    eng = Engine(reg)
    small = eng.run(demo_graph(), target="5", dpi=60)
    big = eng.run(demo_graph(), target="5", dpi=200)
    assert small["5"]["key"] == big["5"]["key"]  # same node, same inputs
    assert len(big["5"]["preview"]["png"]) > len(small["5"]["preview"]["png"])
    changed = eng.run(demo_graph(n_genes=301), target="5")
    assert changed["5"]["key"] != small["5"]["key"]


def test_kenkyu_mode_prints_its_address_and_stops_with_stdin(tmp_path):
    import json
    import os
    import urllib.request

    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    proc = subprocess.Popen([sys.executable, "-m", "nagare", str(EXAMPLES), "--port", "0", "--kenkyu"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    try:
        line = proc.stdout.readline().strip()
        assert line.startswith("nagare: ready http://127.0.0.1:"), line
        url = line.split()[-1]
        with urllib.request.urlopen(url + "api/info", timeout=30) as r:
            info = json.load(r)
            assert info["name"] == "nagare" and info["kenkyu"] >= 1
        with urllib.request.urlopen(url + "api/nodes", timeout=30) as r:
            assert any(t["id"] == "rnaseq.pca" for t in json.load(r)["types"])
        with urllib.request.urlopen(url, timeout=30) as r:  # the page uses relative addresses
            page = r.read().decode()
            assert 'src="app.js"' in page and 'src="/app.js"' not in page
        proc.stdin.close()  # kenkyu stopping
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
