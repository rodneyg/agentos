"""COS-44 (Nov 22 2026): Dots skipped 26 of 30 Ashby roles (T-12111, T-12114, T-12117) on required questions with no standing answer
(street or mailing address, consent choices, preference lists), and Company-26 roles kept coming back after the company's own
2-per-90-days limit was used. build_batch now reads the public Ashby form and screens those roles out before the batch is built."""
import unittest
from _rt import Base


def form(*fields):
    return {"data": {"jobPosting": {"id": "x", "applicationForm": {"sections": [{"fieldEntries": [
        {"isRequired": req, "field": {"title": t}} for t, req in fields]}]}}}}


class AshbyFormPrescreen(Base):
    def test_address_and_consent_block(self):
        import build_batch as b
        got = b.ashby_form_blockers("docker", "x", post=lambda body: form(("Name", True), ("Physical Mailing Address", True),
                                                                           ("Interview Recording Consent", True), ("Comments", False)))
        self.assertEqual(got, ["Physical Mailing Address", "Interview Recording Consent"])

    def test_essays_and_normal_fields_pass(self):
        import build_batch as b
        got = b.ashby_form_blockers("curri", "x", post=lambda body: form(("Name", True), ("Your Location", True),
                                                                          ("Why do you want to work at Curri?", True),
                                                                          ("Will you now or in the future require sponsorship?", True)))
        self.assertEqual(got, [])

    def test_preference_lists_block_and_optional_ignored(self):
        import build_batch as b
        got = b.ashby_form_blockers("s", "x", post=lambda body: form(("Which industries are you interested in?", True),
                                                                      ("Home Address", False)))
        self.assertEqual(got, ["Which industries are you interested in?"])

    def test_untitled_consent_checkbox_blocks(self):
        import build_batch as b
        d = form(("Name", True))
        d["data"]["jobPosting"]["applicationForm"]["sections"][0]["fieldEntries"].append(
            {"isRequired": True, "field": {"title": "", "type": "MultiValueSelect", "selectableValues": [
                {"label": "By checking this box, you consent to the collection of your personal data for recruitment marketing purposes."}]}})
        self.assertEqual(len(b.ashby_form_blockers("doit", "x", post=lambda body: d)), 1)

    def test_arbitration_conflicts_references_block(self):
        import build_batch as b
        got = b.ashby_form_blockers("g", "x", post=lambda body: form(("Do you have any conflicts of interest?", True),
                                                                      ("I consent to binding arbitration", True),
                                                                      ("I agree Headway may contact references beyond the ones I provide", True)))
        self.assertEqual(len(got), 3)

    def test_degree_in_description_regex(self):
        import build_batch as b
        self.assertTrue(b.DEGREE_REQ.search("Requires a PhD in electrical engineering"))
        self.assertTrue(b.DEGREE_REQ.search("Bachelor's degree in CS or equivalent"))
        self.assertFalse(b.DEGREE_REQ.search("5+ years building React apps"))

    def test_unreadable_form_is_none_not_a_block(self):
        import build_batch as b
        self.assertIsNone(b.ashby_form_blockers("s", "x", post=lambda body: {"data": {"jobPosting": None}}))


if __name__ == "__main__":
    unittest.main()
