#!/usr/bin/env python3
"""Handoff iMessages must not carry a phone number. Fill from the local profile instead."""
import re
import unittest

import handoff_runner as hr

# Fictional test numbers only. Never use Rodney's real number here.
FAKE = "+1 555-010-9999"
FAKE2 = "(212) 555-0100"
PHONE_VALUE_RE = re.compile(r"(?:\+?1[\s.\-()]*)?\b\d{3}[\s.\-()]*\d{3}[\s.\-()]*\d{4}\b")

ROLES = [
    {
        "company": "ExampleCo",
        "role": "Senior Software Engineer",
        "url": "https://jobs.ashbyhq.com/exampleco/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/application",
        "comp": "$180K-$200K",
        "answers": {
            "Phone": FAKE,
            "Location": "United States",
            "Are you legally authorized to work in the country where this role is based?": "Yes",
            "LinkedIn Profile": "https://www.linkedin.com/in/exampleowner",
            "Mobile number": FAKE2,
        },
    }
]


class HandoffRenderNoPhone(unittest.TestCase):
    def _check(self, agent: str):
        text = hr.render(agent, "T-TEST-NO-PHONE", ROLES, sweep_open=False)
        self.assertNotRegex(text, PHONE_VALUE_RE, msg=f"{agent} message leaked a phone number")
        self.assertNotIn("555-010-9999", text)
        self.assertNotIn("555-0100", text)
        self.assertNotIn("5550109999", text.replace(" ", "").replace("-", ""))
        self.assertIn("candidate/application_answers.md", text)
        self.assertIn("The number is not in this message", text)
        # Other non-phone answers still go through.
        self.assertIn("LinkedIn Profile", text)
        self.assertIn("United States", text)
        # Must not trip the local-path send gate.
        self.assertIsNone(hr.LOCAL_PATH_RE.search(text), msg=f"{agent} message hit LOCAL_PATH_RE")
        return text

    def test_dots_handoff_has_no_phone(self):
        self._check("dots")

    def test_instinct_handoff_has_no_phone(self):
        self._check("instinct")

    def test_public_answers_drops_phone_keys_and_values(self):
        kept = hr.public_answers({
            "Phone": FAKE,
            "Location": "United States",
            "cell": FAKE2,
            "Salary": "$200,000",
        })
        keys = [q for q, _ in kept]
        blob = " ".join(a for _, a in kept)
        self.assertEqual(keys, ["Location", "Salary"])
        self.assertIsNone(PHONE_VALUE_RE.search(blob))


if __name__ == "__main__":
    unittest.main(verbosity=2)
