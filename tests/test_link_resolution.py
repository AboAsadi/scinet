import unittest
from scinet_link_resolution import build_index, resolve

class ResolverTests(unittest.TestCase):
    def get(self, links, doi="10.1111/aphw.70248"):
        return resolve(build_index(links)[0], doi)
    def test_path(self):
        self.assertEqual(self.get([("/paper/10.1111/aphw.70248", "title")])[1], "unique")
    def test_encoded_path(self):
        self.assertEqual(self.get([("/paper/10.1111%2Faphw.70248", "")])[1], "unique")
    def test_exact_anchor(self):
        self.assertEqual(self.get([("/request/123", "DOI: 10.1111/APHW.70248")])[1], "unique")
    def test_prefix_collision(self):
        self.assertEqual(self.get([("/paper/10.1111/aphw.702480", "")])[1], "missing")
    def test_duplicate_link(self):
        self.assertEqual(self.get([("/request/123", "10.1111/aphw.70248")]*2)[1], "unique")
    def test_ambiguous(self):
        self.assertEqual(self.get([("/request/123", "10.1111/aphw.70248"),("/request/124", "10.1111/aphw.70248")])[1], "ambiguous")
    def test_conflicting_doi(self):
        self.assertEqual(self.get([("/paper/10.1111/aphw.70248", "10.1111/other")])[1], "missing")
    def test_action(self):
        self.assertEqual(self.get([("/request/take/123", "10.1111/aphw.70248")])[1], "missing")
    def test_external(self):
        self.assertEqual(self.get([("https://example.com/paper/10.1111/aphw.70248", "")])[1], "missing")
    def test_unknown_query(self):
        self.assertEqual(self.get([("/request/123?action=take", "10.1111/aphw.70248")])[1], "missing")
    def test_unknown_route(self):
        self.assertEqual(self.get([("/account/123", "10.1111/aphw.70248")])[1], "missing")
    def test_second_real_doi(self):
        self.assertEqual(self.get([("/request/938", "10.1016/j.biopsych.2025.02.419")], "10.1016/j.biopsych.2025.02.419")[1], "unique")

if __name__ == "__main__":
    unittest.main()
