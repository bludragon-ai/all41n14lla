"""Second-view benchmark: does indexing the questions a memory answers help recall?

The question this measures: a user asks for a memory weeks later in their own words. Does the
memory land in the top results when recall can match only the note's own wording (baseline),
versus when each note also carries ``answers``, two to four questions it answers?

Data (``benchmarks/second_view/``), written by three separate hands so the test cannot be
tuned to itself:

- ``memories.json``  40 everyday memories (work, home, health), written first.
- ``answers.json``   3 questions per memory, written by a model that saw ONLY the memories.
- ``queries.json``   2 queries per memory, written by a different model run that saw ONLY the
  memories: a ``paraphrase`` (avoids the note's distinctive words) and a ``direct`` one
  (reuses a key word or two).

Honesty notes, stated up front:
- Small and synthetic: 40 memories, 80 queries, one corpus. It shows direction, not a law.
- Both writers were language models, so their word choices may overlap more than a real
  user's would with a real assistant's. Real gain is probably smaller than measured here.
- ``answers`` only helps when the caller fills it. A memory saved without it behaves as before.
- No embeddings anywhere: this is still SQLite FTS5 + BM25, offline, deterministic.

Run it yourself:

    .venv/bin/python benchmarks/second_view.py
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from all41n14lla.engine.nodes import MemoryNode, NodeType
from all41n14lla.engine.retrieval import retrieve
from all41n14lla.engine.storage import Storage, default_db_path, folder_for

DATA = Path(__file__).parent / "second_view"
TOP_K = 5


def _load(name: str):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def _rank_of(storage: Storage, query: str, target_id: str) -> int | None:
    """1-based rank of the target memory among the top 40 results, or None if absent."""
    hits = retrieve(storage, query, limit=40).results
    for i, (node, _score) in enumerate(hits, start=1):
        if node.id == target_id:
            return i
    return None


def run(with_answers: bool) -> dict[str, dict[str, float]]:
    memories, answers, queries = _load("memories.json"), _load("answers.json"), _load("queries.json")
    out: dict[str, dict[str, float]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        with Storage(default_db_path(vault)) as storage:
            for m in memories:
                nt = NodeType(m["type"])
                node = MemoryNode(
                    type=nt, content=m["text"], id=m["id"],
                    answers=list(answers[m["id"]]) if with_answers else [],
                )
                node.write(vault / folder_for(nt) / f"{node.id}.md")
                storage.upsert_node(node)
            for kind in ("paraphrase", "direct"):
                ranks = [_rank_of(storage, queries[m["id"]][kind], m["id"]) for m in memories]
                n = len(ranks)
                out[kind] = {
                    "n": n,
                    "recall@1": sum(1 for r in ranks if r == 1) / n,
                    f"recall@{TOP_K}": sum(1 for r in ranks if r and r <= TOP_K) / n,
                    "mrr": sum(1.0 / r for r in ranks if r) / n,
                    "not_found": sum(1 for r in ranks if r is None),
                }
    return out


def main() -> None:
    base, second = run(with_answers=False), run(with_answers=True)
    report = {"baseline": base, "second_view": second}
    (DATA / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for kind in ("paraphrase", "direct"):
        print(f"\n{kind} queries (n={base[kind]['n']})")
        print(f"  {'metric':<12}{'baseline':>10}{'second view':>14}")
        for metric in ("recall@1", f"recall@{TOP_K}", "mrr", "not_found"):
            b, s = base[kind][metric], second[kind][metric]
            fmt = "{:>10.0f}{:>14.0f}" if metric == "not_found" else "{:>10.3f}{:>14.3f}"
            print(f"  {metric:<12}" + fmt.format(b, s))


if __name__ == "__main__":
    main()
