import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock

from complaint_router.assess import FIELDS, REVIEW, VERSION, assess_case
from complaint_router.classify import classify_cases, ensure_case_columns
from complaint_router.intake import ProcessingError
from complaint_router.intake_demo import demo_emails
from complaint_router.intake_save import run_saved
from complaint_router.sheets_store import CASES, SheetsStore
from test_classify import Classifier
from test_sheets import ACCOUNT, FakeSheets, Provider


class AssessmentTests(unittest.TestCase):
    def test_assessment_is_opt_in_validated_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            store = SheetsStore(FakeSheets(), "fictional", Path(directory))
            store.init()
            run_saved(demo_emails()[:1], Provider(), store, ACCOUNT)
            ensure_case_columns(store, [*FIELDS.values(), VERSION, REVIEW])
            case = store.snapshot()[1][CASES][1][0]
            factory = Mock()
            self.assertEqual(assess_case(store, case, factory), "awaiting")
            factory.assert_not_called()

            classify_cases(store, Classifier)
            before = store.snapshot()[1]
            factory.return_value.assess.return_value = '{}'
            with self.assertRaises(ProcessingError):
                assess_case(store, case, factory)
            self.assertEqual(store.snapshot()[1], before)

            result = dict.fromkeys(FIELDS, "Check the reported issue.")
            result.update(severity="MEDIUM", compliance_risk="UNKNOWN")
            factory.return_value.assess.return_value = json.dumps(result)
            self.assertEqual(assess_case(store, case, factory), "assessed")
            headers, row = store.snapshot()[1][CASES]
            self.assertEqual(dict(zip(headers, row))[REVIEW], "Needs human review")
            for header, value in zip(before[CASES][0], before[CASES][1]):
                if header not in {*FIELDS.values(), VERSION, REVIEW}:
                    self.assertEqual(row[headers.index(header)], value)
            factory.reset_mock()
            self.assertEqual(assess_case(store, case, factory), "skipped")
            factory.assert_not_called()
