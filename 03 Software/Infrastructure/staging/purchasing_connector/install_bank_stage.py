"""Install optional Purchasing evidence UI on the separate Bank STAGING image.

No Bank native module is edited, and no Bank schema or state is touched.
Only the staging entry point is extended. A standalone Bank image without
the optional environment flag remains entirely unchanged in behavior.
"""
from pathlib import Path

entry = Path("/srv/bank/staging_bank_server.py")
code = entry.read_text(encoding="utf-8")
needle = "    app = website.app\n"
insertion = """    app = website.app
    # Optional Purchasing Supplier evidence (no WHO/WHY decisions or writes).
    from bank_optional_purchasing_stage import register_optional_purchasing_bank_stage
    register_optional_purchasing_bank_stage(app, SessionFactory=SessionFactory)
"""
if "from bank_optional_purchasing_stage import register_optional_purchasing_bank_stage" not in code:
    if code.count(needle) != 1:
        raise RuntimeError("Unexpected Bank staging entry point; refusing patch")
    entry.write_text(code.replace(needle, insertion, 1), encoding="utf-8")
print("Optional Purchasing connector installed on isolated Bank staging only.")
