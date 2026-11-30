import importlib.util
import tempfile
from pathlib import Path

import uvicorn

module = Path.cwd() / "packages/tally-server/scripts/benchmark_navigation.py"
spec = importlib.util.spec_from_file_location("navigation_benchmark", module)
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)
root = Path(tempfile.mkdtemp(prefix="tally-browser-navigation-"))
app = benchmark.make_sample(root, 10000)
app.state.ctx.books.create("Synthetic small book")
uvicorn.run(app, host="127.0.0.1", port=8437, log_level="warning")
