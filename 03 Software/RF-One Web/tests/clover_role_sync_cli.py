"""Test helper: run the clover_role_sync command in-process and return its JSON output."""
import contextlib
import importlib.util
import io
import json
import os

_PATH = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "RF-One Data Store", "clover_role_sync.py"))


def run(argv):
    spec = importlib.util.spec_from_file_location("clover_role_sync_command", _PATH)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        module.main(argv)
    return json.loads(out.getvalue())
