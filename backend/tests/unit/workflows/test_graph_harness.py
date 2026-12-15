"""Drives the V2 pre-publish eval/sandbox harness as part of the test suite.

The harness compiles every registered LangGraph workflow, runs it hermetically
(fake providers, no-op facts), proves each gate interrupts for HITL and resumes
to ``completed``, and asserts every mutation routed through the shared
ToolExecutor. We run it as a subprocess because the harness monkeypatches module
globals process-wide; isolating it keeps those patches out of the rest of the
suite.
"""
import os
import re
import subprocess
import sys

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))


def _hermetic_env(tmp_path):
    """The harness on a throwaway database, never a developer's local one.

    Left to itself the subprocess connects wherever the shell points (the bundled
    Postgres under ./dev.sh, an old SQLite file otherwise), so the result depended
    on the state of that database. DATABASE_URL takes precedence over every other
    source; the Lakebase and bundled-Postgres switches are cleared to be sure.
    """
    env = {k: v for k, v in os.environ.items() if k not in ("LOCAL_POSTGRES", "PGHOST", "DATABASE_URL")}
    env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'harness.db'}"
    return env


def test_all_v2_graphs_green(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "app.workflows.harness"],
        cwd=_BACKEND_DIR,
        capture_output=True,
        text=True,
        env=_hermetic_env(tmp_path),
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, f"V2 harness failed:\n{output}"

    # Last summary line: "<passed>/<total> graphs green | ToolExecutor calls=N (mutating=M)"
    m = re.search(r"(\d+)/(\d+) graphs green \| ToolExecutor calls=(\d+) \(mutating=(\d+)\)", output)
    assert m, f"could not find harness summary in output:\n{output}"
    passed, total, calls, mutating = (int(g) for g in m.groups())

    assert total >= 1, "no graphs registered"
    assert passed == total, f"only {passed}/{total} V2 graphs green:\n{output}"
    # Mutations must flow through the governed executor, never raw providers.
    assert mutating >= 1, "expected at least one mutating ToolExecutor call"
    assert calls >= mutating
    # The authored graphs must still match their committed golden transcripts.
    assert "transcripts match golden" in output, (
        f"transcript drift vs golden (run `python -m app.workflows.harness --capture` "
        f"if intended):\n{output}"
    )


def test_transcript_diff_detects_drift():
    """The golden diff flags status/tool/gate changes and add/remove of graphs."""
    from app.workflows.harness import _diff_transcripts

    golden = {
        "wf_a": {"tools": ["t1"], "mutating": 1, "gates": 1, "status": "completed"},
        "wf_gone": {"tools": [], "mutating": 0, "gates": 0, "status": "completed"},
    }
    current = {
        "wf_a": {"tools": ["t1", "t2"], "mutating": 1, "gates": 1, "status": "completed"},
        "wf_new": {"tools": ["t3"], "mutating": 1, "gates": 0, "status": "completed"},
    }
    drift = _diff_transcripts(golden, current)
    blob = "\n".join(drift)
    assert "wf_a.tools" in blob       # changed tool list
    assert "wf_new: new graph" in blob
    assert "wf_gone: missing" in blob

    # Identical -> no drift.
    assert _diff_transcripts(golden, golden) == []
