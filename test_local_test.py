"""Path/environment guard checks; no app import, network, or existing data."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import local_test


class LocalIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.patch=patch.object(local_test,'ROOT',self.root)
        self.patch.start();self.addCleanup(self.patch.stop)

    def test_new_dataset_only_and_reject_unknown_directory(self):
        target=local_test.dataset(create=True)
        self.assertEqual(target.parent,self.root/'local-test-data')
        self.assertEqual(json.loads((target/local_test.MARKER).read_text()),local_test.MARKER_VALUE)
        self.assertFalse((target/'data.sqlite3').exists())
        unknown=self.root/'local-test-data'/'unknown'
        unknown.mkdir();(unknown/'private.sqlite3').write_bytes(b'synthetic-placeholder')
        with self.assertRaises(ValueError):local_test.dataset('unknown',create=True)
        for name in ('../instance','C:\\instance','/tmp/example','a/b','..',''):
            with self.subTest(name=name),self.assertRaises(ValueError):local_test.dataset(name,create=True)

    def test_environment_overrides_and_tampering(self):
        target=local_test.dataset(create=True)
        with patch.dict(os.environ,{'STORAGE_BACKEND':'postgres','DATABASE_URL':'synthetic-placeholder',
                'SUPABASE_SERVICE_ROLE_KEY':'synthetic-placeholder','MODEL_CONFIG_ENCRYPTION_KEY':'synthetic-placeholder',
                'SMTP_PASSWORD':'synthetic-placeholder','STUDY_ENV_FILE':'unknown.env',
                'FILE_STORAGE_ROOT':'unknown','HTTP_PROXY':'synthetic-placeholder','EMAIL_AUTH_ENABLED':'true'},clear=True):
            local_test.configure(target)
            self.assertEqual(local_test.validate_runtime(),target)
            self.assertEqual(os.environ['STUDY_ENV_FILE'],'')
            self.assertFalse(any(key in os.environ for key in ('DATABASE_URL','SMTP_PASSWORD','MODEL_CONFIG_ENCRYPTION_KEY','SUPABASE_SERVICE_ROLE_KEY','HTTP_PROXY')))
            os.environ['STUDY_DB_PATH']=str(self.root/'not-test.sqlite3')
            with self.assertRaises(ValueError):local_test.validate_runtime()

    def test_modified_marker_and_restore_selection_rejected(self):
        target=local_test.dataset(create=True)
        (target/local_test.MARKER).write_text('{}')
        with self.assertRaises(ValueError):local_test.dataset(create=True)
        (target.parent/'restored-selection.json').write_text('{"dataset":"../instance"}')
        with self.assertRaises(ValueError):local_test.restored_name()

    def test_hardlinked_file_is_rejected_before_database_open(self):
        target=local_test.dataset(create=True)
        original=self.root/'synthetic-placeholder'
        original.write_bytes(b'not-a-database')
        os.link(original,target/'linked.sqlite3')
        with self.assertRaises(ValueError):local_test.dataset(create=True)


if __name__=='__main__':unittest.main()
