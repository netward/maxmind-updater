import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server/providers"))
from managed_candidate import settings, execute

class ManagedCandidateTests(unittest.TestCase):
    def test_default_disabled(self):
        self.assertEqual(settings({}),(False,False))
        with patch("managed_candidate.private_dir") as root:
            execute(Path("/unused"),Path("/unused"),{})
            root.assert_not_called()

    def test_explicit_opt_in(self):
        self.assertEqual(settings({"candidate_build":{"enabled":True}}),(True,False))
        self.assertEqual(settings({"candidate_build":{"enabled":True,"allow_unverified_bgp":True}}),(True,True))

    def test_invalid_options(self):
        for value in (None,True,{"enabled":"false"},{"allow_unverified_bgp":1},{"publish":True}):
            with self.assertRaises(ValueError):
                settings({"candidate_build":value})
