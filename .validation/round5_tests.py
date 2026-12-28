"""Run application logic with mock models and fresh temporary data only."""
import json
import os
from pathlib import Path
import sys
import unittest
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
# Clear inherited config before imports; individual cases replace DB paths before startup.
import local_test
local_test.configure(ROOT/'local-test-data'/'verify-unopened')
os.environ.pop('LOCAL_TEST_ONLY',None)
os.environ['ALLOWED_HOSTS']='127.0.0.1,localhost,testserver'
suite=unittest.defaultTestLoader.loadTestsFromNames(['test_round5_agent.AdditionalAgentTests','test_round5_agent.LocalTransportTests','test_local_test'])
result=unittest.TextTestRunner(verbosity=1).run(suite)
evidence={'scope':'round5 mocked model, temporary synthetic databases only','real_api_verified':False,
          'tests':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'passed':result.wasSuccessful()}
(ROOT/'.validation/round5-tests-result.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')
sys.exit(0 if result.wasSuccessful() else 1)
