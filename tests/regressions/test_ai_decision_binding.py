import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import operating_loop

class DecisionBindingTests(unittest.TestCase):
    def test_prioritization_id_follows_selected_winner(self):
        ranked = [{'key': 'chosen'}, {'key': 'other'}]
        out = operating_loop._bind_ai_decision_to_winner(ranked, 'decision-1')
        self.assertEqual(out[0]['ai_decision_id'], 'decision-1')
        self.assertNotIn('ai_decision_id', out[1])

if __name__ == '__main__':
    unittest.main()
