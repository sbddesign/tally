"""#148: compare the old and new extractors over every eval question, with no model. Usage: dataset_replay.py <old_source_identity.py>."""
import importlib.util
import sys

from tally_agent import source_identity as new
from tally_agent.evals.dataset import ALL

spec = importlib.util.spec_from_file_location("old_source_identity", sys.argv[1])
old = importlib.util.module_from_spec(spec)
sys.modules["old_source_identity"] = old
spec.loader.exec_module(old)
changed = [
    ex.id
    for ex in ALL
    if old.literal_source_id(ex.question) != new.literal_source_id(ex.question)
    or bool(old._IMPORT_INTENT.search(ex.question)) != bool(new._IMPORT_INTENT.search(ex.question))
    or bool(old._HISTORY_IMPORT_INTENT.search(ex.question)) != bool(new._HISTORY_IMPORT_INTENT.search(ex.question))
]
print(f"questions={len(ALL)} changed={changed}")
