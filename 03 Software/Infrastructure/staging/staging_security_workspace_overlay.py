"""Add the staging-only workspace without replacing MyRF personal home."""
from pathlib import Path
import sys
p=Path(sys.argv[1])
code=p.read_text()
if 'install_staging_workspace(app)' not in code:
    code += ("\n# Staging development dashboard; MyRF personal home stays at /myrf/home.\n"
             "from staging_security_workspace import install_staging_workspace\n"
             "install_staging_workspace(app)\n")
compile(code,str(p),"exec")
p.write_text(code)
print('STAGING_SECURITY_WORKSPACE_PATCH_PASS',flush=True)
