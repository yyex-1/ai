"""Affected old authentication/isolation tests, confined to a new synthetic tree."""
from pathlib import Path
import io
import ipaddress
import json
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import local_test
name='verify-r9-regression-'+uuid.uuid4().hex[:12]
target=local_test.dataset(name,create=True)
local_test.configure(target);local_test.validate_runtime()
def audit(event,args):
    if event=='sqlite3.connect':
        candidate=Path(args[0]).resolve()
        if not candidate.is_relative_to(target):raise OSError('Regression DB outside new synthetic tree')
    if event in ('socket.connect','socket.getaddrinfo','socket.gethostbyname','socket.gethostbyaddr'):
        address=args[1][0] if event=='socket.connect' and isinstance(args[1],tuple) else args[0]
        if address not in ('127.0.0.1','::1','localhost'):raise OSError('External regression connection forbidden')
sys.addaudithook(audit)
original=tempfile.TemporaryDirectory
def temporary(*args,**kwargs):
    kwargs['dir']=target
    return original(*args,**kwargs)
from fastapi.testclient import TestClient
def loopback_client(*args,**kwargs):
    # These older tests assume TestClient's testserver hostname. Keep the real
    # application host check intact and instead use the supported loopback URL.
    kwargs.setdefault('base_url','http://127.0.0.1')
    return TestClient(*args,**kwargs)
result={'scope':'old auth/isolation regressions in fresh synthetic tree; outside SQLite/network blocked','passed':False}
try:
    with patch.object(tempfile,'TemporaryDirectory',side_effect=temporary),patch('fastapi.testclient.TestClient',side_effect=loopback_client):
        suite=unittest.TestLoader().loadTestsFromNames(['test_no_email','test_local_test'])
        stream=io.StringIO();run=unittest.TextTestRunner(stream=stream,verbosity=1).run(suite)
    result.update(passed=run.wasSuccessful(),tests=run.testsRun,failures=len(run.failures),errors=len(run.errors))
    if not run.wasSuccessful():print(stream.getvalue())
finally:
    if local_test.dataset(name)==target:shutil.rmtree(target)
    result['synthetic_dataset_removed']=not target.exists()
    (ROOT/'.validation/round9-regression-result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))
sys.exit(0 if result['passed'] and result['synthetic_dataset_removed'] else 1)
