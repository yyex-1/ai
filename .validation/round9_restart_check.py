"""New interpreter persistence check against an explicitly marked synthetic target."""
from pathlib import Path
from datetime import datetime
import json
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import local_test
name=sys.argv[1]
if not name.startswith('verify-r9-api-'):raise SystemExit('Synthetic target required')
target=local_test.dataset(name)
local_test.configure(target);local_test.validate_runtime();local_test.install_boundaries(target)
import storage
import reminders
storage.initialize_database();reminders.initialize()
reminders.clock=lambda:datetime.fromisoformat(sys.argv[3])
data=reminders.inbox(int(sys.argv[2]),claim=True)
entry=next(e for e in data['today'] if e['id']=='race')
ok=entry['status']=='snoozed' and entry['snoozed_until']==reminders.clock().timestamp()+600
print(json.dumps({'snoozed':ok,'no_delivery':data['delivered']==[]}))
sys.exit(0 if ok and not data['delivered'] else 1)
