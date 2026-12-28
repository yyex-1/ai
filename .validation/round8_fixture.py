"""New synthetic-only HTTP fixture. No model calls or existing data reads."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
import local_test
name=sys.argv[1]
if not name.startswith('verify-r8-'):
    raise SystemExit('New round8 synthetic dataset required')
target=local_test.dataset(name,create=True)
local_test.configure(target)
local_test.validate_runtime()
local_test.install_boundaries(target)
import server
sys.argv=['server.py','0']
server.main()
